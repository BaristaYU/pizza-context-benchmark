from base64 import b64decode
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pizzabench import computer_use, providers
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
