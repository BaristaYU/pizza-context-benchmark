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
from .game import GameWindow, run_plan
from .game_cli import read_json
from .kitchen import COATING_GRID, REGION_CELLS, cut_lines, painted_cells, region_of
from .providers import CancelledRequest


PROTOCOL_VERSION = "pizza-screen-v1"
SCORING_VERSION = "computer-use-plan-v1"
VIEWPORT = (1120, 790)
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


class ScreenEnvironment:
    """Expose a single kitchen window whose callbacks run on the Tk thread."""

    def __init__(self, case, *, stop=None, grab=None):
        import tkinter as tk

        self.grab = window_grabber() if grab is None else grab
        self.plan = production_steps(case["tool_calling"])
        self.interactions = []
        self.stop = stop
        order = {"id": case["id"], "label": case["id"], "state": case["state"], "answer": case["answer"],
                 "question": {"order_text": "Follow the supplied production plan."}}
        try:
            root = self.root = tk.Tk()
        except tk.TclError as exc:
            raise ai_runner.ObservationError("Could not open the Tk kitchen window.") from exc
        try:
            self.window = GameWindow(root, [order], order["id"], play_only=True)
            root.geometry(f"{VIEWPORT[0]}x{VIEWPORT[1]}")
            root.resizable(False, False)
            root.protocol("WM_DELETE_WINDOW", self.cancel)
            root.update_idletasks()
        except BaseException:
            root.destroy()
            raise

    @property
    def session(self):
        return self.window.session

    def cancel(self):
        if self.stop is not None:
            self.stop.set()
        self.close()

    def close(self):
        if not self.window.closed:
            self.window.close()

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
        try:
            frame = self.grab(window=self.root.winfo_id())
            if frame.size != VIEWPORT:
                raise ai_runner.ObservationError(f"Unexpected kitchen capture dimensions: {frame.size}")
            with BytesIO() as buffer:
                frame.save(buffer, format="PNG")
                data = buffer.getvalue()
        except OSError as exc:
            raise ai_runner.ObservationError("Could not capture the Tk kitchen window.") from exc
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


def run_case(case, session, *, stop=None, **options):
    screen = ScreenEnvironment(case, stop=stop)
    try:
        return ai_runner.run_agent(case, session, stop=stop, environment=screen, observe_image=screen.capture, **options)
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
