"""Evaluate a proposed plan by replaying it in an isolated copy of the kitchen."""

import json
from time import monotonic

from . import structured_eval
from .environment import ToolError
from .execution_eval import assess_execution, validate_plan
from .game_cli import tool_definitions
from .kitchen import Kitchen
from .reasoning import validate_answer
from .task_inputs import build_task_input


PROMPT_FORMAT = "planning-a-state-tools-v2"
SCORING_VERSION = "planning-replay-v2"


def open_kitchen(case):
    state = case.get("state")
    if (not isinstance(state, dict) or state.get("environment_version") != Kitchen.version
            or case.get("environment_version", Kitchen.version) != Kitchen.version):
        raise ValueError(f"Expected initial state for kitchen {Kitchen.version}")
    return Kitchen.from_state(state)


def preflight_cases(cases):
    for case in cases:
        try:
            open_kitchen(case)
            validate_answer(case["answer"])
        except (KeyError, TypeError, ValueError, ToolError) as exc:
            raise ValueError(f"{case.get('id')}: Planning requires a valid A and initial S ({exc})") from exc


def reference_kitchen_plan(case):
    plan = validate_plan(case["tool_calling"])
    if any(action["tool"] not in Kitchen.ACTIONS for action in plan):
        raise ValueError("The reference plan must use kitchen actions only.")
    return plan


def build_prompt(case):
    inputs = build_task_input(case, "Planning")
    inputs["tools"] = [spec for spec in tool_definitions(open_kitchen(case), allow_clarification=False)
                       if spec["name"] != "finish"]
    return ("Return a JSON array of executable actions for the given initial state and requirements. "
            'Each action must have a "tool" and an "args" object. Use only the listed tools and '
            "their arguments. The next_pizza_id in the state is used by the next create action. "
            "Choose a complete allowed alternative if needed. For topping coordinates, a point with x < 0 "
            "is on the left half and a point with x >= 0 is on the right half. A topping with whole "
            "placement needs points on both halves. Box every pizza with serve to complete the plan. "
            "Return the entire plan without commentary.\n\n" + json.dumps(inputs, ensure_ascii=False))


def assess_response(case, text, *, actions=(), max_tools=None, interruption=None):
    try:
        plan = validate_plan(structured_eval.parse_response(text, actions=actions))
    except ValueError as exc:
        return {"normalized_answer": None, "score": structured_eval.format_error(exc)}
    return {"normalized_answer": plan, **assess_plan(case, plan, max_tools=max_tools, interruption=interruption)}


def assess_plan(case, plan, *, max_tools=None, interruption=None):
    """Replay a validated plan and check the resulting pizzas against this case's A."""
    kitchen = open_kitchen(case)
    failure = None
    limit = interruption() if interruption else None
    for step, action in enumerate(plan, 1):
        if limit:
            break
        if max_tools is not None and step > max_tools:
            limit = "tool_limit"
            break
        try:
            kitchen.call(action["tool"], action["args"])
        except ToolError as exc:
            failure = {"step": step, **action, "error": str(exc)}
            break
        if interruption:
            limit = interruption()
    execution = kitchen.execution()
    evaluation = assess_execution(case["answer"], execution)
    outcome = evaluation["outcome"]
    submitted = execution["final_state"]["submitted"]
    if limit:
        status = limit
    elif failure:
        status = "execution_error"
    elif not submitted:
        status = "not_submitted"
    else:
        status = "passed" if outcome["passed"] else "condition_mismatch"
    errors = ([f"Step {failure['step']} ({failure['tool']}): {failure['error']}"] if failure else [])
    errors.extend(outcome["errors"])
    score = {"passed": status == "passed", "status": status, "errors": errors,
             "differences": outcome["errors"]}
    return {**({"termination": limit} if limit else {}), "score": score, "execution": execution,
            "evaluation": {**evaluation, "passed": score["passed"]},
            "replay_failure": failure, "submitted": submitted}


def run_case(case, session, *, max_tools=150, max_seconds=None, stop=None, request_delay=None, **options):
    deadline = monotonic() + max_seconds if max_seconds is not None else None

    def interruption(delay=0):
        if stop is not None and stop.is_set():
            return "cancelled"
        if deadline is not None and monotonic() + delay >= deadline:
            return "time_limit"
        return None

    def assess(case, text, *, actions):
        return assess_response(case, text, actions=actions, max_tools=max_tools, interruption=interruption)

    def before_request():
        return interruption(request_delay() if request_delay is not None else 0)

    report = structured_eval.run_case(case, session, task="Planning", scoring_version=SCORING_VERSION,
                                      prompt_for=build_prompt, assess=assess, stop=stop,
                                      before_request=before_request, **options)
    report["limits"].update(tools=max_tools, seconds=max_seconds)
    return report


def estimate_cost(cases, provider, model, config=None):
    preflight_cases(cases)
    return structured_eval.estimate_cost(cases, provider, model, config, task="Planning", prompt_for=build_prompt,
                                         reference_for=lambda case: case.get("tool_calling", []))
