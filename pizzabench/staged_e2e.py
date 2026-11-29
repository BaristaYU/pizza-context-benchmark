"""Pass model-produced L, A and T through the pipeline and grade the resulting E."""

from functools import partial
import json
from math import ceil
from time import monotonic

from . import ai_runner, linguistics_form, nlu, planning, reasoning, structured_eval
from .execution_eval import validate_plan


TASK = "Staged E2E"
PROMPT_FORMAT = "staged-e2e-v1"
SCORING_VERSION = "staged-e2e-v1"
STAGE_PROMPT_FORMATS = {"nlu": nlu.PROMPT_FORMAT, "reasoning": reasoning.PROMPT_FORMAT,
                        "planning": planning.PROMPT_FORMAT}


def preflight_cases(cases, *, nlu_stage):
    planning.preflight_cases(cases)
    for case in cases:
        try:
            nlu.question_input(case, stage=nlu_stage)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{case.get('id')}: Staged E2E requires Q for {nlu_stage} ({exc})") from exc


def _stage_prompts(case, nlu_stage):
    def reasoning_prompt(form):
        return reasoning.build_prompt({"linguistics": {reasoning.INPUT_STAGE: form}})

    def planning_prompt(answer):
        return planning.build_prompt({"state": case["state"], "answer": answer})

    return (
        ("nlu", lambda _: nlu.build_prompt(case, stage=nlu_stage), linguistics_form.validate),
        ("reasoning", reasoning_prompt, reasoning.validate_answer),
        ("planning", planning_prompt, validate_plan),
    )


def _parse_stage(validate, _case, text, *, actions):
    try:
        document = validate(structured_eval.parse_response(text, actions=actions))
    except ValueError as exc:
        return {"normalized_answer": None, "score": structured_eval.format_error(exc)}
    return {"normalized_answer": document}


def run_case(case, provider, model, open_session, *, nlu_stage, stop, config, request_delay, max_requests,
             max_tools, max_seconds, max_cost_usd=None, on_event=None, substitution=None):
    started = monotonic()
    deadline = started + max_seconds
    max_requests = min(max_requests, len(STAGE_PROMPT_FORMATS))
    report = {"case_id": case["id"], "task": TASK, "input_stage": nlu_stage,
              "scoring_version": SCORING_VERSION, "environment_version": case["state"]["environment_version"],
              "provider": provider, "model": model, "requests": 0, "usage": [],
              "stages": {}, "submitted": False, "score": None, "failed_stage": None,
              "termination": "finished", "error": None, "error_code": None,
              "limits": {"requests": max_requests, "tools": max_tools, "seconds": max_seconds,
                         "cost_usd": max_cost_usd}}
    report["cost"] = ai_runner.cost_of([], provider, model, config)
    if substitution and substitution["ineligible_reason"]:
        return {**report, "termination": "ineligible", "error": substitution["ineligible_reason"],
                "elapsed_seconds": round(monotonic() - started, 3)}
    if substitution:
        for name, fixed in substitution["fixed"].items():
            report["stages"][name] = {**fixed, "termination": "finished", "requests": 0, "usage": []}

    def interruption():
        if stop.is_set():
            return "cancelled"
        if monotonic() >= deadline:
            return "time_limit"
        return None

    last_fixed = next(reversed(report["stages"].values()), {})
    previous = last_fixed.get("normalized_answer")
    for name, build_prompt, validate in _stage_prompts(case, nlu_stage)[len(report["stages"]):]:
        limit = interruption()
        if limit is None and report["requests"] >= max_requests:
            limit = "request_limit"
        if limit is None and max_cost_usd is not None and report["cost"]["total_usd"] >= max_cost_usd:
            limit = "cost_limit"
        if limit:
            report.update(termination=limit, failed_stage=name)
            break

        prompt = build_prompt(previous)
        remaining = deadline - monotonic() - request_delay()
        if remaining <= 0:
            report.update(termination="time_limit", failed_stage=name)
            break
        session = open_session(timeout=remaining)
        try:
            stage = structured_eval.run_case({"id": case["id"]}, session, task=name,
                                             scoring_version=SCORING_VERSION, prompt_for=lambda _: prompt,
                                             assess=partial(_parse_stage, validate), stop=stop, config=config)
        except KeyboardInterrupt:
            stop.set()
            report.update(termination="cancelled", failed_stage=name)
            break
        finally:
            session.close()
        stage["source"] = "model"
        report["stages"][name] = stage
        report.setdefault("model_settings", stage["model_settings"])
        report["requests"] += stage["requests"]
        report["usage"].extend(stage["usage"])
        report["cost"] = ai_runner.cost_of(report["usage"], provider, model, config)
        if on_event:
            on_event({"requests": report["requests"], "stages": dict(report["stages"])})

        previous = stage.get("normalized_answer")
        if stage["termination"] != "finished" or previous is None:
            report.update(termination=stage["termination"], failed_stage=name, score=stage["score"],
                          error=stage["error"], error_code=stage["error_code"])
            break
    else:
        report.update(planning.assess_plan(case, previous, max_tools=max_tools, interruption=interruption))
        if not report["score"]["passed"]:
            report["failed_stage"] = "execution"

    report["elapsed_seconds"] = round(monotonic() - started, 3)
    return report


def estimate_cost(cases, provider, model, config, *, nlu_stage, max_requests, substitution=None):
    """Estimate the generation chain locally, using drafting samples only for sizes."""
    preflight_cases(cases, nlu_stage=nlu_stage)
    ratio = ai_runner.FALLBACK_TOKENS_PER_CHARACTER
    rows = []
    for case in cases:
        forms = case.get("linguistics")
        sample_form = forms.get(nlu_stage) if isinstance(forms, dict) else None
        if not isinstance(sample_form, dict):
            sample_form = {"pizzas": [linguistics_form.empty_pizza()]}
        samples = (sample_form, case["answer"], case.get("tool_calling"))
        tokens = []
        pair = substitution["pairs"][case["id"]] if substitution else None
        steps = list(zip(_stage_prompts(case, nlu_stage), (None, *samples), samples))
        start = len(pair["fixed"]) if pair else 0
        if pair and pair["ineligible_reason"]:
            steps = []
        for (name, prompt, _), previous, sample in steps[start:start + max_requests]:
            input_tokens = ceil(len(prompt(previous)) * ratio["prompt"])
            output_tokens = ceil(len(json.dumps(sample, ensure_ascii=False)) * ratio["conversation"]) if sample else 1000
            tokens.append({"stage": name, "input": input_tokens, "output": output_tokens})
        optimistic = ai_runner.cost_of(tokens, provider, model, config)
        conservative = ai_runner.cost_of([{**stage, "output": stage["output"] + 400} for stage in tokens],
                                         provider, model, config)
        rows.append({"case_id": case["id"], "stages": tokens,
                     "optimistic_usd": optimistic["total_usd"] if tokens else 0.0,
                     "conservative_usd": conservative["total_usd"] if tokens else 0.0})
    priced = all(row["optimistic_usd"] is not None for row in rows)
    return {"task": TASK, "input_stage": nlu_stage, "provider": provider, "model": model, "cases": len(rows),
            **({"reference_stage": substitution["stage"]} if substitution else {}),
            "optimistic_usd": round(sum(row["optimistic_usd"] for row in rows), 6) if priced else None,
            "conservative_usd": round(sum(row["conservative_usd"] for row in rows), 6) if priced else None,
            "assumption": "Local draft sizes; one request per stage up to the request limit, 400 extra output tokens per "
                          "stage in the conservative estimate. Missing drafts use a blank one-pizza form or 1000 plan tokens.",
            "rows": rows}
