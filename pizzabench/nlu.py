"""Independent validation and scoring of the order form L."""

from functools import partial
import json

from . import linguistics_form, structured_eval
from .task_inputs import build_task_input


PROMPT_FORMAT = "nlu-q-form-v3"
SCORING_VERSION = "nlu-l-v1"


def question_input(case, *, stage):
    if stage not in linguistics_form.STAGES:
        raise ValueError(f"Unsupported NLU stage: {stage}")
    inputs = build_task_input(case, "NLU", clarified=stage == "clarified")
    if not all(isinstance(text, str) and text.strip() for text in inputs["question"].values()):
        raise ValueError("order and visible clarification must be nonempty strings")
    return inputs


def build_prompt(case, *, stage):
    inputs = question_input(case, stage=stage)
    return ('Return one JSON object with exactly one top-level key, "pizzas". "pizzas" is a nonempty JSON array '
            'with one object per ordered pizza. Each pizza object contains every pizza-level boolean option '
            'listed below and a "sides" array. Include one side object for a whole pizza or two when "half_and_half" '
            'is true. Each side object contains every listed side option ID as a flat boolean key. '
            'Toppings, exclusions, categories and recipes are groups of individual keys. Set unchecked options to false. '
            "Use only the customer utterance or utterances provided below.\n\n"
            f"{linguistics_form.schema_description()}\n\n{json.dumps(inputs, ensure_ascii=False)}")


def preflight_cases(cases, *, stage):
    if stage not in linguistics_form.STAGES:
        raise ValueError(f"Unsupported NLU stage: {stage}")
    for case in cases:
        try:
            question_input(case, stage=stage)
            linguistics_form.validate(case["linguistics"][stage])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{case.get('id')}: NLU requires Q and a valid {stage} L ({exc})") from exc


def assess_response(expected, text, *, actions=()):
    try:
        document = structured_eval.parse_response(text, actions=actions)
    except ValueError as exc:
        return {"normalized_answer": None, "score": structured_eval.format_error(exc)}
    assessment = linguistics_form.compare(expected, document)
    if assessment["form_error"]:
        return {"normalized_answer": None, "score": structured_eval.format_error(assessment["form_error"])}
    passed, differences = assessment["passed"], assessment["differences"]
    return {"normalized_answer": document, "score": {
        "passed": passed, "status": "passed" if passed else "condition_mismatch",
        "errors": differences, "differences": differences,
    }}


def run_case(case, session, *, stage, **options):
    def assess(case, text, *, actions):
        return assess_response(case["linguistics"][stage], text, actions=actions)

    return structured_eval.run_case(case, session, task="NLU", scoring_version=SCORING_VERSION,
                                    input_stage=stage, prompt_for=partial(build_prompt, stage=stage),
                                    assess=assess, **options)


def estimate_cost(cases, provider, model, config=None, *, stage):
    preflight_cases(cases, stage=stage)
    result = structured_eval.estimate_cost(cases, provider, model, config, task="NLU",
                                           prompt_for=partial(build_prompt, stage=stage),
                                           reference_for=lambda case: case["linguistics"][stage])
    return {**result, "input_stage": stage}
