"""Reuse the earlier stages of a saved Staged E2E case for a paired experiment."""

from collections import Counter
from pathlib import Path

from . import linguistics_form, planning, reasoning, staged_e2e
from .batch import dataset_fingerprint, locate_case_result, validate_case_ids
from .controls import digest, source_digest
from .data_io import read_json


STAGE_NAMES = {"l": "nlu", "a": "reasoning", "t": "planning"}
VERSION = "reference-substitution-v1"


def uses_model(experiment):
    return experiment is None or (experiment["stage"] != "t"
                                  and any(not pair["ineligible_reason"] for pair in experiment["pairs"].values()))


def _reference(case, stage, nlu_stage):
    if stage == "l":
        return linguistics_form.validate(case["linguistics"][nlu_stage])
    if stage == "a":
        return reasoning.validate_answer(case["answer"])
    plan = planning.reference_kitchen_plan(case)
    if not planning.assess_plan(case, plan)["score"]["passed"]:
        raise ValueError("The reference T does not produce a submitted order that satisfies A")
    return plan


def load_baseline(folder, cases, *, replace_stage, nlu_stage, provider, model):
    """Check a baseline and prepare each case's fixed prefix and single replacement."""
    if replace_stage not in STAGE_NAMES:
        raise ValueError("Reference substitution requires L, A or T")
    folder = Path(folder).resolve()
    manifest = read_json(folder / "run_manifest.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("controls"), dict):
        raise ValueError("The baseline requires a Staged E2E run manifest with recorded controls")
    controls = manifest["controls"]
    ids = [case["id"] for case in cases]
    validate_case_ids(ids)
    if (controls.get("task") != staged_e2e.TASK or controls.get("reference_stage")
            or controls.get("scoring_version") != staged_e2e.SCORING_VERSION):
        raise ValueError("The baseline must be a Staged E2E run without a reference substitution")
    if controls.get("input_stage") != nlu_stage or (manifest.get("provider"), manifest.get("model")) != (provider, model):
        raise ValueError("Use the same NLU input condition, provider and model as the baseline")
    if ids != manifest.get("case_ids") or dataset_fingerprint(cases) != manifest.get("dataset_fingerprint"):
        raise ValueError("Use the same cases, in the same order, and the same data as the baseline")

    target = STAGE_NAMES[replace_stage]
    names = list(STAGE_NAMES.values())
    preceding = names[:names.index(target)]
    validators = {"nlu": linguistics_form.validate, "reasoning": reasoning.validate_answer}
    pairs = {}
    for case in cases:
        case_id = case["id"]
        record = read_json(locate_case_result(folder, case_id))
        if (not isinstance(record, dict)
                or (record.get("case_id"), record.get("provider"), record.get("model")) != (case_id, provider, model)):
            raise ValueError(f"{case_id}: The baseline result has a different case or model")
        score = record.get("score") or {}
        if record.get("termination") == "finished" and (not isinstance(score, dict) or type(score.get("passed")) is not bool):
            raise ValueError(f"{case_id}: The baseline result is missing its grading verdict")
        if not isinstance(score, dict):
            score = {}
        baseline = {"termination": record.get("termination"), "passed": bool(score.get("passed")),
                    "status": score.get("status"), "failed_stage": record.get("failed_stage")}
        pair = {"baseline": baseline, "fixed": {}, "ineligible_reason": None}
        pairs[case_id] = pair
        if baseline["termination"] != "finished":
            pair["ineligible_reason"] = "The baseline ended before a grading result"
            continue
        stages = record.get("stages") or {}
        if not isinstance(stages, dict):
            raise ValueError(f"{case_id}: Invalid baseline stage records")
        if not isinstance(stages.get(target), dict) or any(
                not isinstance(stages.get(name), dict) or stages[name].get("normalized_answer") is None for name in preceding):
            pair["ineligible_reason"] = "The baseline did not produce the inputs preceding the selected stage"
            continue
        try:
            for name in preceding:
                value = validators[name](stages[name]["normalized_answer"])
                pair["fixed"][name] = {"source": "baseline", "normalized_answer": value}
            value = _reference(case, replace_stage, nlu_stage)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{case_id}: Invalid baseline output or reference {replace_stage.upper()} ({exc})") from exc
        pair["fixed"][target] = {"source": "reference", "normalized_answer": value}

    return {"folder": str(folder), "stage": replace_stage, "manifest": manifest, "pairs": pairs,
            "fingerprint": digest({"manifest": manifest, "stage": replace_stage, "pairs": pairs})}


def apply_controls(controls, experiment):
    original = experiment["manifest"]
    if (controls["fingerprint"] != original.get("control_fingerprint")
            or controls["service_fingerprint"] != original.get("service_fingerprint")):
        raise ValueError("Use the same Staged E2E code, limits and service settings as the baseline")
    condition = {"reference_stage": experiment["stage"], "baseline_fingerprint": experiment["fingerprint"],
                 "baseline_control_fingerprint": controls["fingerprint"], "reference_substitution_version": VERSION,
                 "reference_substitution_source": source_digest(__file__)}
    return {**controls, **condition, "fingerprint": digest(condition)}


def compare(experiment, reports):
    """Count paired grading outcomes; leave interrupted or ineligible cases visible."""
    rows = []
    transitions = {(True, True): "both_passed", (False, True): "recovered",
                   (True, False): "regressed", (False, False): "both_failed"}
    for report in reports:
        case_id = report["case_id"]
        pair = experiment["pairs"][case_id]
        baseline = pair["baseline"]
        score = report.get("score") or {}
        paired = not pair["ineligible_reason"] and report["termination"] == "finished"
        passed = bool(score.get("passed")) if paired else None
        transition = transitions[baseline["passed"], passed] if paired else "unpaired"
        if pair["ineligible_reason"]:
            transition = "ineligible"
        rows.append({"case_id": case_id, "baseline": baseline, "substitution_passed": passed,
                     "termination": report["termination"], "grading_status": score.get("status"),
                     "failed_stage": report.get("failed_stage"), "transition": transition,
                     "ineligible_reason": pair["ineligible_reason"]})
    counts = Counter(row["transition"] for row in rows)
    paired = sum(counts[state] for state in transitions.values())
    before = counts["both_passed"] + counts["regressed"]
    after = counts["both_passed"] + counts["recovered"]
    return {"baseline_directory": experiment["folder"], "baseline_fingerprint": experiment["fingerprint"],
            "reference_stage": experiment["stage"], "paired": paired, "baseline_passed": before,
            "substitution_passed": after, "recovered": counts["recovered"], "regressed": counts["regressed"],
            "counts": dict(counts), "difference_percentage_points": round(100 * (after - before) / paired, 2) if paired else None,
            "rows": rows}
