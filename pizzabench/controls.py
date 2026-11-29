"""Experiment identity for kitchen model runs. Never rewrites prompts, tools or API parameters.

Two fingerprints are kept apart:

* ``fingerprint`` covers what every compared run must share: the prompt format, rules,
  tool definitions, kitchen and grading code, data and budgets.
* ``service_fingerprint`` covers how one service is called: API, transport, output
  limits and other generation settings. A resumed run must keep both. Runs on different
  services can be compared when the first matches, and the comparison report lists the
  service settings that differ instead of treating them as equal.
"""

import hashlib
import json
from pathlib import Path

from . import computer_use, nlu, planning, reasoning, staged_e2e
from .ai_runner import PROMPT_FORMAT
from .batch import dataset_fingerprint
from .game_cli import PROTOCOL_VERSION, ToolEnvironment, tool_definitions
from .kitchen import Kitchen


ROOT = Path(__file__).resolve().parent.parent
CONTROLLED_FILES = ("pizzabench/ai_runner.py", "pizzabench/game_cli.py", "pizzabench/environment.py",
                    "pizzabench/menu.py", "pizzabench/kitchen.py", "pizzabench/game.py",
                    "pizzabench/grading.py", "pizzabench/execution_eval.py",
                    "docs/pizza_domain_rules.md", "data/menu.json")
SERVICE_FILES = ("pizzabench/providers.py",)
TASK_NAMES = {"e2e": "E2E", "nlu": "NLU", "reasoning": "Reasoning", "planning": "Planning",
              "tool-use": "Tool Use", "computer-use": "Computer Use", "staged-e2e": staged_e2e.TASK}
STRUCTURED_TASKS = {"nlu": nlu, "reasoning": reasoning, "planning": planning}
STRUCTURED_FILES = ("pizzabench/structured_eval.py", "pizzabench/task_inputs.py", "pizzabench/game_cli.py")
TASK_FILES = {
    "nlu": ("pizzabench/nlu.py", "pizzabench/linguistics_form.py"),
    "reasoning": ("pizzabench/reasoning.py", "pizzabench/l_to_a.py", "pizzabench/linguistics_form.py",
                  "pizzabench/wiki_orders.py", "pizzabench/menu.py", "data/menu.json"),
    "planning": ("pizzabench/planning.py", "pizzabench/reasoning.py", "pizzabench/kitchen.py",
                 "pizzabench/environment.py", "pizzabench/grading.py", "pizzabench/execution_eval.py"),
    "tool-use": ("pizzabench/game_cli.py", "pizzabench/environment.py", "pizzabench/planning.py"),
    "computer-use": ("pizzabench/computer_use.py", "pizzabench/game_render.py", "pizzabench/game_cli.py",
                     "pizzabench/environment.py", "pizzabench/planning.py", "pizzabench/reasoning.py"),
}
OPERATIONAL_SETTINGS = {"provider", "model", "request_interval_seconds", "request_timeout_ms", "retry_attempts",
                        "transport"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def source_digest(path):
    """Hash text independent of a byte-order mark and CRLF/LF checkouts."""
    text = Path(path).read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def initial_event(case, task, environment_options=None):
    options = dict(environment_options or {})
    if task == "tool-use":
        planning.open_kitchen(case)
        options["reference_plan"] = planning.reference_kitchen_plan(case)
    return ToolEnvironment(case, **options).ready()


def build_controls(cases, settings, *, rules=None, request_interval=3, max_requests=60,
                   max_tools=150, max_seconds=900, max_consecutive_errors=5, max_cost_usd=None,
                   task="e2e", nlu_stage="initial", environment_options=None, initial_events=None):
    identity = {"version": 1, "dataset_fingerprint": dataset_fingerprint(cases)}
    if task in STRUCTURED_TASKS:
        stage = STRUCTURED_TASKS[task]
        experiment = {**identity, "task": TASK_NAMES[task],
                      "source_files": {name: source_digest(ROOT / name) for name in STRUCTURED_FILES + TASK_FILES[task]},
                      "prompt_format": stage.PROMPT_FORMAT, "scoring_version": stage.SCORING_VERSION,
                      "limits": {"requests": 1, "seconds": max_seconds, "cost_usd": max_cost_usd}}
        if task == "nlu":
            experiment["input_stage"] = nlu_stage
        elif task == "reasoning":
            experiment["input_stage"] = reasoning.INPUT_STAGE
        elif task == "planning":
            experiment["limits"]["tools"] = max_tools
    elif task == "staged-e2e":
        files = (STRUCTURED_FILES + TASK_FILES["nlu"] + TASK_FILES["reasoning"] + TASK_FILES["planning"]
                 + ("pizzabench/staged_e2e.py",))
        experiment = {**identity, "task": staged_e2e.TASK, "input_stage": nlu_stage,
                      "source_files": {name: source_digest(ROOT / name) for name in dict.fromkeys(files)},
                      "prompt_format": staged_e2e.PROMPT_FORMAT, "scoring_version": staged_e2e.SCORING_VERSION,
                      "stage_prompt_formats": dict(staged_e2e.STAGE_PROMPT_FORMATS),
                      "environment": Kitchen.version,
                      "limits": {"requests": min(max_requests, len(staged_e2e.STAGE_PROMPT_FORMATS)),
                                 "tools": max_tools, "seconds": max_seconds, "cost_usd": max_cost_usd}}
    else:
        screen = task == "computer-use"
        files = CONTROLLED_FILES + TASK_FILES.get(task, ())
        tools = computer_use.gesture_tools() if screen else tool_definitions(Kitchen(), allow_clarification=task != "tool-use")
        experiment = {**identity,
                      "source_files": {name: source_digest(ROOT / name) for name in files},
                      "prompt_format": "screen-ready-event-v1" if screen else PROMPT_FORMAT,
                      "rules_sha256": hashlib.sha256(rules.encode("utf-8")).hexdigest() if rules else None,
                      "tool_definitions_sha256": digest(tools),
                      "protocol_version": computer_use.PROTOCOL_VERSION if screen else PROTOCOL_VERSION,
                      "limits": {"requests": max_requests, "tools": max_tools, "seconds": max_seconds,
                                 "consecutive_errors": max_consecutive_errors, "cost_usd": max_cost_usd}}
        if not screen:
            if initial_events is None:
                initial_events = [initial_event(case, task, environment_options) for case in cases]
            experiment["initial_events_sha256"] = digest(initial_events)
        if task == "tool-use":
            experiment.update(task="Tool Use", scoring_version="tool-use-plan-v1")
        elif screen:
            experiment.update(task="Computer Use", scoring_version=computer_use.SCORING_VERSION,
                              viewport=list(computer_use.VIEWPORT))
    generation = {key: value for key, value in settings.items() if key not in OPERATIONAL_SETTINGS}
    service = {"version": 1, "provider": settings.get("provider"),
               "source_files": {name: source_digest(ROOT / name) for name in SERVICE_FILES},
               "generation_settings": generation,
               "operational_settings": {key: settings.get(key) for key in sorted(OPERATIONAL_SETTINGS - {"model"})
                                        if key in settings} | {"request_interval_seconds": float(request_interval)}}
    return {**experiment, "fingerprint": digest(experiment),
            "service": service, "service_fingerprint": digest(service)}
