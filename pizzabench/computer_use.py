"""Independent execution through pixels and gestures in one Tk kitchen window."""

from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from inspect import signature
from io import BytesIO
import json
from math import ceil
import sys

from . import ai_runner, planning
from .environment import ToolError
from .execution_eval import assess_execution, plan_adherence
from .game import FONT, GREEN, INK, MUTED, PAPER, GameWindow, run_plan
from .game_cli import read_json
from .kitchen import COATING_GRID, REGION_CELLS, cut_lines, painted_cells, region_of
from .providers import CancelledRequest


PROTOCOL_VERSION = "pizza-screen-v2"
SCORING_VERSION = "computer-use-plan-v1"
VIEWPORT = (1120, 790)
WORD_LAYOUTS = ((12, 10, True), (11, 9, True), (10, 9, False), (9, 9, False))
INSTRUCTIONS = (
    "Follow the provided production plan using only the attached kitchen screen and the screen tools. "
    "Coordinates are integer pixels in that image with the origin at the top-left. "
    "Click an ingredient to select it. Apply sauce or cheese using an area fill or brush gestures. "
    "For toppings, click for one piece or drag for multiple pieces in the indicated area. "
    "Make cuts with edge-to-edge drags through the center. Box each pizza, then click the delivery button. "
    "A fresh image is attached on the next request."
)


def gesture_tools():
    pixel = {"type": "integer", "minimum": 0}
    point = {"type": "array", "items": pixel, "minItems": 2, "maxItems": 2}
    fields = {
        "click": ("Click the control or cooking board at x, y.", {"x": pixel, "y": pixel}),
        "drag": ("Drag on the cooking board through the given [x, y] points.",
                 {"points": {"type": "array", "items": point, "minItems": 2, "maxItems": 64}}),
        "scroll": ("Scroll a visible ingredient or action list at x, y. Positive steps move down.",
                   {"x": pixel, "y": pixel, "steps": {"type": "integer", "minimum": -10, "maximum": 10}}),
        "observe": ("Read an updated kitchen image on the next request.", {}),
    }
    return [{"name": name, "description": desc, "parameters": {"type": "object", "properties": args,
            "required": list(args), "additionalProperties": False}} for name, (desc, args) in fields.items()]


def production_steps(actions):
    """Group adjacent gestures by their production effect, preserving action order."""
    groups = []
    for action in actions:
        tool, args = action["tool"], action["args"]
        if not action.get("ok", True) or tool == "observe":
            continue
        effect = None
        if tool in {"paint", "fill"}:
            region = args.get("region", "whole")
            cells = REGION_CELLS[region] if tool == "fill" else painted_cells(args["points"], region)
            if not cells:
                continue
            effect = [COATING_GRID[index] for index in sorted(cells)]
            args = {key: args[key] for key in ("pizza", "item", "kind") if key in args}
            tool = "coat"
        elif tool == "place_toppings":
            args, effect = {"pizza": args["pizza"], "kind": args["kind"]}, args["points"]
        elif tool == "cut":
            args, effect = {"pizza": args["pizza"]}, [args["angle"]]
        step = {"tool": tool, "args": dict(args)}
        if effect is not None and groups and groups[-1][0] == step:
            groups[-1][1].extend(effect)
        else:
            groups.append((step, None if effect is None else list(effect)))

    for step, effect in groups:
        tool, args = step["tool"], step["args"]
        if tool in {"coat", "place_toppings"}:
            args["region"] = region_of(effect)
            if tool == "place_toppings":
                args["count"] = len(effect)
        elif tool == "cut":
            args["lines"] = cut_lines(effect)
    return [step for step, _ in groups]


def preflight_cases(cases):
    planning.preflight_cases(cases)
    for case in cases:
        try:
            reference = run_plan(case, planning.reference_kitchen_plan(case))
            if not reference["score"]["passed"]:
                raise ValueError("the reference plan does not satisfy the order")
        except (KeyError, TypeError, ToolError, ValueError) as exc:
            raise ValueError(f"{case['id']}: Computer Use requires a valid reference plan ({exc})") from exc


def window_grabber():
    if sys.platform != "win32":
        raise ValueError("Computer Use window capture requires Windows.")
    try:
        from PIL import ImageGrab
    except ImportError as exc:
        raise ValueError("Install Pillow 11.2.1 or later for Computer Use window capture.") from exc
    if "window" not in signature(ImageGrab.grab).parameters:
        raise ValueError("Install Pillow 11.2.1 or later for Computer Use window capture.")
    return ImageGrab.grab


class ScreenDisplay:
    """One kitchen window kept open across Computer Use cases."""

    def __init__(self):
        self.root = self.window = self.stop = None
        self.closed = False

    def show(self, order, *, stop=None):
        """Rebuild the kitchen for one case inside the same window."""
        import tkinter as tk

        if self.closed:
            raise CancelledRequest()
        if self.root is None:
            try:
                self.root = tk.Tk()
            except tk.TclError as exc:
                raise ai_runner.ObservationError("Could not open the Tk kitchen window.") from exc
        else:
            self.root.update()
            if self.closed:
                raise CancelledRequest()
            self.window.closed = True
            for child in self.root.winfo_children():
                child.destroy()
        self.stop = stop
        self.window = GameWindow(self.root, [order], order["id"], play_only=True)
        self.root.geometry(f"{VIEWPORT[0]}x{VIEWPORT[1]}")
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.cancel)
        self.root.update_idletasks()
        return self.window

    def show_question(self, question):
        """Draw the customer's words in the order area, for the person and the model alike.

        Long words get smaller type. Words that still do not fit are shortened with an ellipsis,
        so their length alone never stops a run. Returns the layout used.
        """
        texts = [question.get(key) or "" for key in ("order_text", "clarification_text")]
        if not any(texts):
            return None
        speech = self.window.order_label.master
        area = speech.master
        left, width = speech.winfo_x(), area.winfo_width() - speech.winfo_x()
        for layout in WORD_LAYOUTS:
            words = self._fitted_words(area, width, texts, layout)
            if words:
                break
        shortened = False
        if not words:
            texts = [" ".join(text.split()) for text in texts]
            words = self._fitted_words(area, width, texts, layout)
        while not words:
            longest = max((0, 1), key=lambda index: len(texts[index]))
            kept = texts[longest].rstrip("…")
            if not kept:
                raise ai_runner.ObservationError("The order area cannot show the customer's words.")
            texts[longest] = kept[:int(len(kept) * 0.9)].rstrip() + "…"
            shortened = True
            words = self._fitted_words(area, width, texts, layout)
        words.place(x=left, y=0, width=width, height=area.winfo_height(), bordermode="outside")
        return {"font_sizes": list(layout[:2]), "shortened": shortened}

    def _fitted_words(self, area, width, texts, layout):
        order_size, clarification_size, heading = layout
        rows = [("손님의 주문", MUTED, 9, "bold")] if heading else []
        rows += [(texts[0], INK, order_size, "normal"), (texts[1], GREEN, clarification_size, "normal")]
        words = self.window.tk.Frame(area, bg=PAPER)
        for text, color, size, weight in rows:
            if text:
                self.window.tk.Label(words, text=text, bg=PAPER, fg=color, font=(FONT, size, weight), bd=0, pady=0,
                                     wraplength=width - 12, justify="left",
                                     anchor="w").pack(fill="x", pady=(8 if weight == "bold" else 1, 0))
        self.root.update_idletasks()
        if words.winfo_reqwidth() <= width and words.winfo_reqheight() <= area.winfo_height():
            return words
        words.destroy()
        return None

    def cancel(self):
        if self.stop is not None:
            self.stop.set()
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.window is not None and not self.window.closed:
            self.window.close()
        elif self.root is not None:
            self.root.destroy()


class ScreenEnvironment:
    """Expose a single kitchen window whose callbacks run on the Tk thread."""

    def __init__(self, case, *, stop=None, grab=None, display=None):
        self.grab = window_grabber() if grab is None else grab
        self.plan = production_steps(case["tool_calling"])
        self.interactions = []
        self.stop = stop
        self.question = {key: (case.get("question") or {}).get(key) for key in ("order_text", "clarification_text")}
        self.question_shown = False
        self.words_layout = None
        order = {"id": case["id"], "label": case["id"], "state": case["state"], "answer": case["answer"],
                 "question": {"order_text": "Follow the supplied production plan."}}
        self.owns_display = display is None
        self.display = ScreenDisplay() if display is None else display
        try:
            self.window = self.display.show(order, stop=stop)
        except BaseException:
            if self.owns_display:
                self.display.close()
            raise
        self.root = self.display.root

    @property
    def session(self):
        return self.window.session

    def close(self):
        if self.owns_display:
            self.display.close()

    def ready(self):
        return {"event": "ready", "task": "computer_use", "protocol": PROTOCOL_VERSION,
                "environment_version": self.session.kitchen.version,
                "viewport": {"width": VIEWPORT[0], "height": VIEWPORT[1]},
                "instructions": INSTRUCTIONS, "production_plan": deepcopy(self.plan), "tools": gesture_tools()}

    def _update(self):
        if not self.window.closed:
            self.root.update()
        if self.window.closed:
            raise CancelledRequest()

    def capture(self):
        self._update()
        if not self.question_shown:
            self.words_layout = self.display.show_question(self.question)
            self.question_shown = True
            self._update()
        try:
            frame = self.grab(window=self.root.winfo_id())
            if frame.size != VIEWPORT:
                raise ai_runner.ObservationError(f"Unexpected kitchen capture dimensions: {frame.size}")
            with BytesIO() as buffer:
                frame.save(buffer, format="PNG")
                data = buffer.getvalue()
        except OSError as exc:
            raise ai_runner.ObservationError("Could not capture the Tk kitchen window.") from exc
        if self.stop is not None and self.stop.is_set():
            raise CancelledRequest()
        return b64encode(data).decode("ascii"), {"width": frame.width, "height": frame.height,
                                               "sha256": sha256(data).hexdigest()}

    def _point(self, x, y):
        if type(x) is not int or type(y) is not int or not (0 <= x < VIEWPORT[0] and 0 <= y < VIEWPORT[1]):
            raise ToolError("Coordinates must be integer pixels inside the kitchen image.")
        return x + self.root.winfo_rootx(), y + self.root.winfo_rooty()

    @staticmethod
    def _contains(widget, x, y):
        left, top = widget.winfo_rootx(), widget.winfo_rooty()
        return widget.winfo_ismapped() and left <= x < left + widget.winfo_width() and top <= y < top + widget.winfo_height()

    def _hit(self, widget, x, y):
        for child in reversed(widget.winfo_children()):
            if self._contains(child, x, y):
                return self._hit(child, x, y)
        return widget

    def _gesture(self, points):
        canvas = self.window.canvas
        if any(not self._contains(canvas, *point) for point in points):
            raise ToolError("Drag points must stay inside the cooking board.")
        before = len(self.session.kitchen.trace)
        left, top = canvas.winfo_rootx(), canvas.winfo_rooty()
        event_names = ["<ButtonPress-1>"] + ["<B1-Motion>"] * (len(points) - 1) + ["<ButtonRelease-1>"]
        for event, (x, y) in zip(event_names, [*points, points[-1]]):
            canvas.event_generate(event, x=x - left, y=y - top)
        if len(self.session.kitchen.trace) == before and not self.window.status_var.get():
            raise ToolError("No kitchen action was triggered on the board.")

    def _dispatch(self, tool, args):
        if tool == "observe" and not args:
            return
        if tool == "click" and args.keys() == {"x", "y"}:
            point = self._point(args["x"], args["y"])
            widget = self._hit(self.root, *point)
            if isinstance(widget, (self.window.tk.Button, self.window.tk.Radiobutton)):
                if widget.cget("state") == "disabled":
                    raise ToolError("This control is disabled.")
                widget.invoke()
            elif widget is self.window.canvas:
                self._gesture([point])
            else:
                raise ToolError("Click a kitchen control or the cooking board.")
        elif tool == "drag" and args.keys() == {"points"}:
            points = args["points"]
            if not isinstance(points, list) or not 2 <= len(points) <= 64 or any(
                    not isinstance(point, list) or len(point) != 2 for point in points):
                raise ToolError("Drag requires 2 to 64 [x, y] points.")
            self._gesture([self._point(*point) for point in points])
        elif tool == "scroll" and args.keys() == {"x", "y", "steps"}:
            point = self._point(args["x"], args["y"])
            steps = args["steps"]
            if type(steps) is not int or not -10 <= steps <= 10 or steps == 0:
                raise ToolError("Scroll steps must be a nonzero integer from -10 to 10.")
            for canvas in (self.window.topping_canvas, self.window.actions_canvas):
                if self._contains(canvas, *point):
                    canvas.yview_scroll(steps, "units")
                    break
            else:
                raise ToolError("Scroll inside a kitchen list.")
        else:
            raise ToolError("Unknown screen tool or invalid arguments.")

    def request(self, text):
        self._update()
        command = None
        try:
            command = read_json(text)
            if (not isinstance(command, dict) or set(command) - {"tool", "args"}
                    or not isinstance(command.get("tool"), str) or not isinstance(command.get("args", {}), dict)):
                raise ValueError("A screen command needs tool and an optional args object.")
        except (ValueError, RecursionError) as exc:
            response = {"ok": False, "error_type": "invalid_request", "error": str(exc), "done": False}
        else:
            try:
                if self.session.finished:
                    raise ToolError("The order has already been delivered.")
                self.window.status_var.set("")
                self._dispatch(command["tool"], command.get("args", {}))
                error = self.window.status_var.get()
                if error:
                    raise ToolError(error)
                response = {"ok": True, "done": self.session.finished}
            except ToolError as exc:
                response = {"ok": False, "error_type": "tool_error", "error": str(exc), "done": self.session.finished}
        self.interactions.append({"request": command, "response": dict(response)})
        return response

    def report(self):
        report = self.session.report()
        execution = report["execution"]
        evaluation = report["evaluation"] or assess_execution(self.session.order["answer"], execution)
        observed = [{"ok": True, **step} for step in production_steps(execution["trace"])]
        plan = plan_adherence(self.plan, observed)
        evaluation.update(plan=plan, passed=self.session.finished and evaluation["outcome"]["passed"] and plan["passed"])
        return {**report, "task": "computer_use", "evaluation": evaluation, "score": evaluation["outcome"],
                "interactions": deepcopy(self.interactions),
                "protocol_errors": sum(event["response"].get("error_type") == "invalid_request" for event in self.interactions),
                "request_errors": sum(not event["response"]["ok"] for event in self.interactions)}


def run_case(case, session, *, stop=None, display=None, **options):
    screen = ScreenEnvironment(case, stop=stop, display=display)
    try:
        report = ai_runner.run_agent(case, session, stop=stop, environment=screen, observe_image=screen.capture,
                                     **options)
        if screen.words_layout:
            report["screen_words"] = screen.words_layout
        return report
    finally:
        screen.close()


def estimate_cost(cases, provider, model, config, *, max_requests):
    preflight_cases(cases)
    price = ai_runner.model_price(provider, model, config)
    retains_images = provider == "anthropic"
    rows = []
    for case in cases:
        steps = production_steps(case["tool_calling"])
        base = ceil(len(INSTRUCTIONS + json.dumps(steps) + json.dumps(gesture_tools())) * 0.4)
        scenarios = [ai_runner.scenario(base + image_tokens, [{"call": 240, "response": 100}] * turns,
                                        ratio=0.4, reasoning_tokens=reasoning_tokens, price=price,
                                        input_tokens_per_previous_turn=image_tokens if retains_images else 0)
                     for turns, image_tokens, reasoning_tokens in
                     [(min(max_requests, len(steps) * 2 + 1), 1024, 0), (max_requests, 4096, 400)]]
        rows.append({"case_id": case["id"], "production_steps": len(steps),
                     "optimistic_usd": scenarios[0]["total_usd"], "conservative_usd": scenarios[1]["total_usd"]})
    assumption = "Scenarios allow 1024/4096 tokens per image. Provider image and reasoning token counts can differ."
    if retains_images:
        assumption += " Every request also includes the earlier images."
    return {"task": "Computer Use", "provider": provider, "model": model, "cases": len(cases),
            "assumption": assumption,
            "optimistic_usd": round(sum(row["optimistic_usd"] for row in rows), 6) if price else None,
            "conservative_usd": round(sum(row["conservative_usd"] for row in rows), 6) if price else None,
            "rows": rows}
