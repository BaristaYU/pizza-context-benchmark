from base64 import b64decode
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import ctypes
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from pizzabench import batch_engine, computer_use, providers
from pizzabench.data_io import read_json, write_jsonl
from pizzabench.english100 import make_initial_state
from pizzabench.execution_eval import plan_adherence
from scripts import run_benchmark


class ScreenPlanTests(unittest.TestCase):
    def test_split_gestures_match_combined_steps_but_an_extra_piece_fails(self):
        expected = [{"tool": "place_toppings", "args": {"pizza": 1, "kind": "olive",
                     "points": [[-0.2, 0], [0.2, 0]]}},
                    {"tool": "cut", "args": {"pizza": 1, "angle": 0}}]
        observed = [{"tool": "place_toppings", "args": {"pizza": 1, "kind": "olive", "points": [point]}}
                    for point in [[-0.4, 0.1], [0.4, 0.1]]]
        observed.append({"tool": "cut", "args": {"pizza": 1, "angle": 90}})
        wanted = computer_use.production_steps(expected)
        actual = [{"ok": True, **step} for step in computer_use.production_steps(observed)]
        self.assertTrue(plan_adherence(wanted, actual)["passed"])
        observed.insert(1, observed[0])
        extra = [{"ok": True, **step} for step in computer_use.production_steps(observed)]
        self.assertFalse(plan_adherence(wanted, extra)["passed"])


class ScreenTransportTests(unittest.TestCase):
    def test_current_image_is_sent_once_and_claude_preserves_the_signed_prefix(self):
        response = {
            "candidates": [{"content": {"role": "model", "parts": [
                {"functionCall": {"id": "gemini_call", "name": "observe", "args": {}}}]}}],
            "output": [{"type": "function_call", "call_id": "openai_call", "name": "observe", "arguments": "{}"}],
            "content": [{"type": "thinking", "thinking": "Mock reasoning", "signature": "mock-signature"},
                        {"type": "tool_use", "id": "claude_call", "name": "observe", "input": {}}],
            "choices": [{"message": {"tool_calls": [{"id": "chat_call", "type": "function",
                         "function": {"name": "observe", "arguments": "{}"}}]}}],
        }
        for provider, adapter in providers.SESSIONS.items():
            with self.subTest(provider=provider), patch.object(providers, "request_json", return_value=response) as request:
                session = adapter("mock-key", "mock-model")
                actions, _ = session.ask("production prompt", computer_use.gesture_tools(), image="first-frame-sentinel")
                self.assertEqual(actions, [{"tool": "observe", "args": {}}])
                first = json.loads(json.dumps(request.call_args.args[2]))
                self.assertIn("first-frame-sentinel", json.dumps(first))
                session.reply([{"ok": True}])
                session.ask("production prompt", computer_use.gesture_tools(), image="second-frame-sentinel")
                second = request.call_args.args[2]
                submitted = json.dumps(second)
                self.assertIn("production prompt", submitted)
                self.assertEqual(submitted.count("second-frame-sentinel"), 1)
                self.assertIn('"ok"', submitted.replace(r'\"', '"'))
                if provider == "anthropic":
                    self.assertEqual(second["messages"][:2], [*first["messages"],
                                                            {"role": "assistant", "content": response["content"]}])
                else:
                    self.assertNotIn("first-frame-sentinel", submitted)
                if provider == "vllm":
                    media = request.call_args.args[2]["messages"][-1]["content"][-1]
                    url = "data:image/png;base64,second-frame-sentinel"
                    self.assertEqual(media["image_url"], {"url": url})


class ScreenKitchenTests(unittest.TestCase):
    def test_computer_cli_captures_tk_and_performs_the_plan_using_pixel_gestures(self):
        try:
            computer_use.window_grabber()
            import tkinter
        except (ImportError, ValueError) as exc:
            self.skipTest(str(exc))
        plan = [{"tool": tool, "args": args} for tool, args in (
            ("create", {"dough": "regular"}), ("spread", {"pizza": 1}),
            ("fill", {"pizza": 1, "item": "sauce", "kind": "tomato", "region": "whole"}),
            ("place_toppings", {"pizza": 1, "kind": "olive", "points": [[-0.4, 0], [0.4, 0]]}),
            ("bake", {"pizza": 1}), ("cut", {"pizza": 1, "angle": -90}), ("serve", {"pizza": 1}))]
        case = {"id": "screen_test", "state": make_initial_state(), "tool_calling": plan,
                "question": {"order_text": "PRIVATE_QUESTION"}, "source": {"recipe": "PRIVATE_RECIPE"},
                "answer": {"pizza_count": 1, "pizzas": [{"sauce": ["tomato"], "cheese": False,
                                                       "toppings": ["olive"], "cuts": 2}]}}
        factory = computer_use.ScreenEnvironment
        screens = []

        def initialize(order, **kwargs):
            screen = factory(order, **kwargs)
            screens.append(screen)
            return screen

        def provider(_url, _headers, body, **_):
            screen = screens[0]
            window = screen.window
            self.assertIsNone(window.panels)
            self.assertNotIn("PRIVATE_", json.dumps(body))
            images = [part["image_url"]["url"] for message in body["messages"]
                      if isinstance(message.get("content"), list) for part in message["content"]
                      if part.get("type") == "image_url"]
            self.assertEqual(len(images), 1)
            self.assertTrue(b64decode(images[0].split(",", 1)[1]).startswith(b"\x89PNG"))
            left, top = screen.root.winfo_rootx(), screen.root.winfo_rooty()

            def click(widget):
                return "click", {"x": widget.winfo_rootx() - left + widget.winfo_width() // 2,
                                 "y": widget.winfo_rooty() - top + widget.winfo_height() // 2}

            def drag(x, y):
                cx, cy, radius = window.geometry()
                return "drag", {"points": [[round(window.canvas.winfo_rootx() - left + cx + radius * p),
                                             round(window.canvas.winfo_rooty() - top + cy)] for p in (x, y)]}

            targets = [
                lambda: ("click", {"x": -1, "y": 0}),
                lambda: click(window.regular_button), lambda: click(window.spread_button),
                lambda: click(window.ingredient_buttons[("sauce", "tomato")]), lambda: click(window.fill_button),
                lambda: click(window.ingredient_buttons[("topping", "olive")]), lambda: drag(-0.4, 0.4),
                lambda: click(window.bake_button), lambda: click(window.cutter_button),
                lambda: drag(-0.94, 0.94), lambda: click(window.serve_button), lambda: click(window.delivery_button),
            ]
            tool, args = targets[len(screen.interactions)]()
            return {"choices": [{"message": {"tool_calls": [{"id": f"step_{len(screen.interactions)}",
                    "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}}], "usage": {}}

        with TemporaryDirectory() as folder:
            data, output = Path(folder) / "cases.jsonl", Path(folder) / "run"
            write_jsonl(data, [case])
            with patch.object(computer_use, "ScreenEnvironment", side_effect=initialize), \
                    patch.object(run_benchmark, "load_api_keys", return_value={"vllm": ""}), \
                    patch.object(providers, "request_json", side_effect=provider), redirect_stdout(StringIO()):
                self.assertEqual(run_benchmark.main(["--task", "computer-use", "--data", str(data), "--provider",
                                                    "vllm", "--model", "offline", "--output-dir", str(output),
                                                    "--request-interval", "0", "--max-requests", "14"]), 0)
            row = read_json(output / "screen_test.json")
            if not screens and row["termination"] == "environment_error":
                self.skipTest(row["error"])
            self.assertEqual(row["termination"], "finished", row.get("error"))
            self.assertTrue(row["evaluation"]["passed"], row["evaluation"])
            self.assertEqual(row["request_errors"], 1)
            self.assertNotEqual(row["turns"][0]["frame"]["sha256"], row["turns"][-1]["frame"]["sha256"])
            self.assertTrue(screens[0].window.closed)
            self.assertEqual(read_json(output / "summary.json")["passed"], 1)


SCREEN_PLAN = [{"tool": tool, "args": args} for tool, args in (
    ("create", {"dough": "regular"}), ("spread", {"pizza": 1}),
    ("fill", {"pizza": 1, "item": "sauce", "kind": "tomato", "region": "whole"}),
    ("place_toppings", {"pizza": 1, "kind": "olive", "points": [[-0.4, 0], [0.4, 0]]}),
    ("bake", {"pizza": 1}), ("cut", {"pizza": 1, "angle": -90}), ("serve", {"pizza": 1}))]


def screen_case(case_id, words):
    return {"id": case_id, "state": make_initial_state(), "tool_calling": deepcopy(SCREEN_PLAN),
            "question": {"order_text": f"PRIVATE_FIRST_{words}", "clarification_text": f"PRIVATE_AGAIN_{words}"},
            "answer": {"pizza_count": 1, "pizzas": [{"sauce": ["tomato"], "cheese": False,
                                                   "toppings": ["olive"], "cuts": 2}]}}


def click_on(screen, widget):
    return "click", {"x": widget.winfo_rootx() - screen.root.winfo_rootx() + widget.winfo_width() // 2,
                     "y": widget.winfo_rooty() - screen.root.winfo_rooty() + widget.winfo_height() // 2}


def drag_on(screen, *positions):
    window = screen.window
    cx, cy, radius = window.geometry()
    left = window.canvas.winfo_rootx() - screen.root.winfo_rootx()
    top = window.canvas.winfo_rooty() - screen.root.winfo_rooty()
    return "drag", {"points": [[round(left + cx + radius * p), round(top + cy)] for p in positions]}


def delivering_gesture(screen):
    window = screen.window
    steps = [lambda: click_on(screen, window.regular_button), lambda: click_on(screen, window.spread_button),
             lambda: click_on(screen, window.ingredient_buttons[("sauce", "tomato")]),
             lambda: click_on(screen, window.fill_button),
             lambda: click_on(screen, window.ingredient_buttons[("topping", "olive")]),
             lambda: drag_on(screen, -0.4, 0.4), lambda: click_on(screen, window.bake_button),
             lambda: click_on(screen, window.cutter_button), lambda: drag_on(screen, -0.94, 0.94),
             lambda: click_on(screen, window.serve_button), lambda: click_on(screen, window.delivery_button)]
    return steps[len(screen.interactions)]()


def tool_reply(step, tool, args):
    return {"choices": [{"message": {"tool_calls": [{"id": f"step_{step}", "type": "function",
            "function": {"name": tool, "arguments": json.dumps(args)}}]}}], "usage": {}}


def widget_box(screen, widget):
    left = widget.winfo_rootx() - screen.root.winfo_rootx()
    top = widget.winfo_rooty() - screen.root.winfo_rooty()
    return left, top, left + widget.winfo_width(), top + widget.winfo_height()


def order_area(screen):
    return screen.window.order_label.master.master


def shown_words(screen):
    """The customer's words drawn in the order area, without its heading."""
    labels = order_area(screen).winfo_children()[-1].winfo_children()
    return [label.cget("text") for label in labels if label.cget("text") != "손님의 주문"]


def png(data):
    from PIL import Image
    return Image.open(BytesIO(b64decode(data))).convert("RGB")


def sent_image(body):
    url, = [part["image_url"]["url"] for message in body["messages"] if isinstance(message.get("content"), list)
            for part in message["content"] if part.get("type") == "image_url"]
    return png(url.split(",", 1)[1])


def window_image(screen):
    return screen.grab(window=screen.root.winfo_id()).convert("RGB")


def difference(first, second):
    from PIL import ImageChops
    return ImageChops.difference(first, second).getbbox()


def within(box, outer):
    return box[0] >= outer[0] and box[1] >= outer[1] and box[2] <= outer[2] and box[3] <= outer[3]


class ScreenBatchTests(unittest.TestCase):
    def setUp(self):
        try:
            computer_use.window_grabber()
            import tkinter
            tkinter.Tk().destroy()
        except Exception as exc:
            self.skipTest(str(exc))
        self.screens, self.displays = [], []
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data, self.output = Path(folder.name) / "cases.jsonl", Path(folder.name) / "run"
        self.cases = [screen_case("screen_one", "ONE"), screen_case("screen_two", "TWO")]
        write_jsonl(self.data, self.cases)

    def run_screens(self, provider, *, resume=False):
        environment, display = computer_use.ScreenEnvironment, computer_use.ScreenDisplay

        def open_environment(order, **kwargs):
            self.screens.append(environment(order, **kwargs))
            return self.screens[-1]

        def open_display():
            self.displays.append(display())
            return self.displays[-1]

        with patch.object(computer_use, "ScreenEnvironment", side_effect=open_environment), \
                patch.object(computer_use, "ScreenDisplay", side_effect=open_display), \
                patch.object(run_benchmark, "load_api_keys", return_value={"vllm": ""}), \
                patch.object(providers, "request_json", side_effect=provider), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return run_benchmark.main(["--task", "computer-use", "--data", str(self.data), "--provider", "vllm",
                                       "--model", "offline", "--request-interval", "0", "--max-requests", "20",
                                       "--resume" if resume else "--output-dir", str(self.output)])

    def assert_closed(self, display):
        self.assertTrue(display.closed)
        self.assertTrue(display.window is None or display.window.closed)
        if display.root is not None:
            with self.assertRaises(Exception):
                display.root.winfo_exists()

    def test_one_window_serves_both_cases_and_the_model_sees_what_the_person_sees(self):
        self.cases[1]["question"] = {key: f"{value} " + "and some more olives " * 6
                                     for key, value in self.cases[1]["question"].items()}
        for case in self.cases:
            case.update(source={"recipe": "PRIVATE_RECIPE"}, linguistics={"clarified": "PRIVATE_ANALYSIS"})
        write_jsonl(self.data, self.cases)
        places, first_states, first_frames, bodies = [], [], [], []

        def provider(_url, _headers, body, **_):
            screen, window = self.screens[-1], self.screens[-1].window
            case = self.cases[len(self.screens) - 1]
            bodies.append(json.dumps(body))
            places.append((screen.root.winfo_id(), screen.root.winfo_rootx(), screen.root.winfo_rooty()))
            sent = sent_image(body)
            self.assertIsNone(difference(sent, window_image(screen)))
            self.assertEqual(shown_words(screen), list(case["question"].values()))
            if not screen.interactions:
                first_states.append((dict(window.kitchen.pizzas), window.tool, window.region_var.get(),
                                     window.status_var.get(), window.topping_canvas.yview()[0], screen.plan))
                widgets = (order_area(screen), window.canvas, window.regular_button, window.delivery_button)
                first_frames.append((sent, [widget_box(screen, widget) for widget in widgets]))
            if len(self.screens) == 2:
                return tool_reply(len(screen.interactions), *delivering_gesture(screen))
            if not screen.interactions:
                window.region_var.set("right")
                window.topping_canvas.yview_scroll(3, "units")
                return tool_reply(0, *click_on(screen, window.regular_button))
            if len(screen.interactions) == 1:
                return tool_reply(1, *click_on(screen, window.ingredient_buttons[("sauce", "tomato")]))
            return tool_reply(len(screen.interactions), "click", {"x": -1, "y": 0})

        self.assertEqual(self.run_screens(provider), 0)
        self.assertEqual((len(self.screens), len(self.displays)), (2, 1))
        self.assertEqual(len(set(places)), 1)
        self.assertEqual(first_states[0], first_states[1])
        self.assertEqual(first_states[1][:5], ({}, ("topping", "olive"), "whole", "", 0.0))
        (first, boxes), (second, other_boxes) = first_frames
        self.assertEqual(boxes, other_boxes)
        changed = difference(first, second)
        self.assertTrue(changed and within(changed, boxes[0]), changed)
        self.assertFalse(any("PRIVATE_" in body for body in bodies))
        rows = [read_json(self.output / f"{case['id']}.json") for case in self.cases]
        self.assertEqual([row["termination"] for row in rows], ["tool_error_limit", "finished"])
        self.assertEqual([row["clarified"] for row in rows], [False, False])
        self.assertEqual(rows[0]["screen_words"], {"font_sizes": [12, 10], "shortened": False})
        self.assertFalse(rows[1]["screen_words"]["shortened"])
        self.assertTrue(rows[1]["evaluation"]["passed"], rows[1]["evaluation"])
        self.assertNotIn("PRIVATE_", json.dumps(rows))
        self.assert_closed(self.displays[0])

    def test_both_utterances_are_in_the_first_frame_the_model_receives(self):
        def first_frame(order_text, clarification_text):
            case = screen_case("screen_one", "ONE")
            case["question"] = {"order_text": order_text, "clarification_text": clarification_text}
            screen = computer_use.ScreenEnvironment(case)
            try:
                first, second = png(screen.capture()[0]), png(screen.capture()[0])
                self.assertIsNone(difference(first, second))
                self.assertIsNone(difference(first, window_image(screen)))
                words = order_area(screen).winfo_children()[-1]
                for label in words.winfo_children():
                    self.assertTrue(label.winfo_ismapped())
                    self.assertTrue(within(widget_box(screen, label), widget_box(screen, words)))
                self.assertFalse(screen.report()["clarified"])
                return first, widget_box(screen, order_area(screen))
            finally:
                screen.close()

        base, area = first_frame("Two olive pizzas, please.", "Olives on both of them.")
        order_change = difference(base, first_frame("Two basil pizzas, please.", "Olives on both of them.")[0])
        clarification_change = difference(base, first_frame("Two olive pizzas, please.", "Basil on both of them.")[0])
        for changed in (order_change, clarification_change):
            self.assertTrue(changed and within(changed, area), changed)
        self.assertLessEqual(order_change[3], clarification_change[1])

    def test_long_words_stay_in_the_same_area_without_stopping_the_run(self):
        longer = {"order_text": "I would like some olives on it. " * 14,
                  "clarification_text": "Just olives, as I said before. " * 8}
        huge = {"order_text": "olive " * 3000, "clarification_text": "Only the clarification is short."}
        self.cases[0]["question"], self.cases[1]["question"] = longer, huge
        write_jsonl(self.data, self.cases)
        seen, canvases = [], []

        def provider(_url, _headers, body, **_):
            screen = self.screens[-1]
            words = order_area(screen).winfo_children()[-1]
            for label in words.winfo_children():
                self.assertTrue(label.winfo_ismapped())
                self.assertTrue(within(widget_box(screen, label), widget_box(screen, order_area(screen))))
            self.assertIsNone(difference(sent_image(body), window_image(screen)))
            seen.append(shown_words(screen))
            if not screen.interactions:
                canvases.append(widget_box(screen, screen.window.canvas))
            return tool_reply(len(screen.interactions), *delivering_gesture(screen))

        self.assertEqual(self.run_screens(provider), 0)
        summary = read_json(self.output / "summary.json")
        self.assertEqual((summary["batch_stop_reason"], summary["passed"]), (None, 2))
        layouts = [read_json(self.output / f"{case['id']}.json")["screen_words"] for case in self.cases]
        self.assertFalse(layouts[0]["shortened"])
        self.assertLess(layouts[0]["font_sizes"][0], 12)
        self.assertTrue(layouts[1]["shortened"])
        self.assertEqual(seen[0], list(longer.values()))
        order, clarification = seen[-1]
        self.assertTrue(order.startswith("olive olive") and order.endswith("…"))
        self.assertEqual(clarification, huge["clarification_text"])
        self.assertEqual((len(canvases), len(set(canvases))), (2, 1))

    def test_cases_without_customer_words_still_run_with_the_production_instruction(self):
        del self.cases[0]["question"]
        self.cases[1]["question"] = {}
        write_jsonl(self.data, self.cases)
        drawn = []

        def provider(_url, _headers, body, **_):
            screen = self.screens[-1]
            self.assertIsNone(screen.words_layout)
            self.assertIsNone(difference(sent_image(body), window_image(screen)))
            drawn.append(screen.window.order_label.winfo_ismapped()
                         and screen.window.order_label.cget("text"))
            return tool_reply(len(screen.interactions), *delivering_gesture(screen))

        self.assertEqual(self.run_screens(provider), 0)
        self.assertEqual(read_json(self.output / "summary.json")["passed"], 2)
        self.assertEqual(set(drawn), {"Follow the supplied production plan."})
        self.assertNotIn("screen_words", read_json(self.output / "screen_one.json"))

    def test_a_run_from_the_earlier_screen_version_is_not_resumed(self):
        def observe(_url, _headers, body, **_):
            return tool_reply(0, "click", {"x": -1, "y": 0})

        with patch.object(computer_use, "PROTOCOL_VERSION", "pizza-screen-v1"):
            self.assertEqual(self.run_screens(observe), 0)
        before = {path.name: path.read_bytes() for path in self.output.glob("*.json")}
        self.assertEqual(self.run_screens(observe, resume=True), 2)
        self.assertEqual(len(self.screens), 2)
        self.assertEqual({path.name: path.read_bytes() for path in self.output.glob("*.json")}, before)

    def test_closing_the_window_stops_the_batch_and_resume_reopens_it_only_when_needed(self):
        def close_window(_url, _headers, body, **_):
            screen = self.screens[-1]
            screen.root.tk.eval(screen.root.protocol("WM_DELETE_WINDOW"))
            return tool_reply(0, "observe", {})

        self.assertEqual(self.run_screens(close_window), 130)
        summary = read_json(self.output / "summary.json")
        self.assertEqual((summary["batch_stop_reason"], len(self.screens)), ("cancelled", 1))
        self.assertEqual(read_json(self.output / "screen_one.json")["termination"], "cancelled")
        self.assertEqual(read_json(self.output / "screen_two.json")["termination"], "not_run")
        self.assert_closed(self.displays[0])

        def deliver(_url, _headers, body, **_):
            screen = self.screens[-1]
            return tool_reply(len(screen.interactions), *delivering_gesture(screen))

        self.assertEqual(self.run_screens(deliver, resume=True), 0)
        self.assertEqual((len(self.screens), len(self.displays)), (3, 2))
        self.assertEqual(read_json(self.output / "summary.json")["passed"], 2)
        self.assert_closed(self.displays[1])
        self.assertEqual(self.run_screens(deliver, resume=True), 0)
        self.assertEqual((len(self.screens), len(self.displays)), (3, 2))

    def test_closing_while_the_words_are_drawn_sends_no_request(self):
        draw = computer_use.ScreenDisplay.show_question
        sent = []

        def close_then_draw(display, question):
            ctypes.windll.user32.PostMessageW(int(display.root.wm_frame(), 16), 0x0010, 0, 0)
            draw(display, question)

        def provider(_url, _headers, body, **_):
            sent.append(body)
            return tool_reply(0, "observe", {})

        with patch.object(computer_use.ScreenDisplay, "show_question", autospec=True, side_effect=close_then_draw):
            self.assertEqual(self.run_screens(provider), 130)
        row = read_json(self.output / "screen_one.json")
        self.assertEqual((sent, row["termination"], row["requests"], row["turns"]), ([], "cancelled", 0, []))
        self.assertEqual(read_json(self.output / "summary.json")["batch_stop_reason"], "cancelled")
        self.assertEqual(read_json(self.output / "screen_two.json")["termination"], "not_run")
        self.assert_closed(self.displays[0])

    def test_a_cancel_during_the_first_capture_never_reaches_the_session(self):
        draw = computer_use.ScreenDisplay.show_question

        class Session:
            provider, model, settings = "vllm", "offline", {}
            asked = 0

            def ask(self, prompt, tools, *, image=None):
                self.asked += 1
                return [], {}

            def reply(self, results, *, idle=None):
                pass

        for name in ("window closed", "stop signal"):
            stop, session = Event(), Session()

            def cancel_then_draw(display, question):
                if name == "stop signal":
                    stop.set()
                else:
                    ctypes.windll.user32.PostMessageW(int(display.root.wm_frame(), 16), 0x0010, 0, 0)
                draw(display, question)

            with self.subTest(name), patch.object(computer_use.ScreenDisplay, "show_question", autospec=True,
                                                  side_effect=cancel_then_draw):
                report = computer_use.run_case(self.cases[0], session, stop=stop, max_requests=2)
                self.assertEqual((session.asked, report["termination"], report["requests"]), (0, "cancelled", 0))

    def test_failures_close_the_window(self):
        def observe(_url, _headers, body, **_):
            return tool_reply(0, "observe", {})

        def broken_grab(**_):
            raise OSError("no frame")

        with patch.object(computer_use, "window_grabber", return_value=broken_grab):
            self.assertEqual(self.run_screens(observe), 0)
        summary = read_json(self.output / "summary.json")
        self.assertEqual((summary["batch_stop_reason"], len(self.screens)), ("environment_error", 1))
        self.assert_closed(self.displays[0])

        self.output = self.output.with_name("broken")
        with patch.object(batch_engine, "store_attempt", side_effect=OSError("disk")):
            self.assertEqual(self.run_screens(lambda *_, **__: tool_reply(0, "click", {"x": -1, "y": 0})), 2)
        self.assert_closed(self.displays[-1])
