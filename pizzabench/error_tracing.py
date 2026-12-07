"""Stage-by-stage error tracing for saved Staged E2E runs.

Reads stored stage outputs and grades each one again with the existing rule-based graders.
It never sends a model request, never changes a stored result and never changes the final
Staged E2E score. Every stage is checked two ways:

* against the reference: L with the NLU grader, A with the Reasoning grader, T by replay
  against the reference A;
* against its own input: A against the A that the menu derives from the model's L, and T by
  replay against the model's A.

Planning is judged by whether the plan executes, is submitted and satisfies A, never by
how closely it follows the reference T.
"""

from collections import Counter

from . import l_to_a, linguistics_form, planning

TRACE_VERSION = "staged-error-trace-v1"
STAGES = ("nlu", "reasoning", "planning")
TRANSITIONS = (("nlu", "reasoning", "reference_match"), ("nlu", "reasoning", "meaning_match"),
               ("reasoning", "planning", "reference_match"))


def _derived_answer(form):
    """The A that the shared menu derives from an L, or None when the L cannot be converted."""
    try:
        return l_to_a.answer_from_form(form)
    except (KeyError, TypeError, ValueError):
        return None


def _same(first, second):
    return first is not None and second is not None and l_to_a.same_answer(first, second)


def information_gap(case, nlu_stage):
    """True when even the reference L for this utterance does not lead to the reference A."""
    derived = _derived_answer(case["linguistics"][nlu_stage])
    return None if derived is None else not l_to_a.same_answer(derived, case["answer"])


def _missing(record, name):
    """Why a stage left no output: not reached, or the stage's own termination or format error."""
    stage = (record.get("stages") or {}).get(name)
    if stage is None:
        return {"status": "not_reached"}
    score = stage.get("score") or (record.get("score") if record.get("failed_stage") == name else None) or {}
    status = score.get("status") or stage.get("termination") or "no_output"
    if status == "finished":
        status = "no_output"
    return {"status": status, "stop_reason": stage.get("stop_reason"), "errors": list(score.get("errors") or [])[:3]}


def _trace_nlu(case, form, nlu_stage):
    reference = case["linguistics"][nlu_stage]
    comparison = linguistics_form.compare(reference, form)
    derived, reference_derived = _derived_answer(form), _derived_answer(reference)
    meaning = _same(derived, reference_derived)
    exact = comparison["passed"]
    return {"status": "passed" if exact else "equivalent_wording" if meaning else "mismatch",
            "reference_match": exact, "meaning_match": meaning,
            "differences": comparison["form_error"] and [comparison["form_error"]] or comparison["differences"]}


def _trace_reasoning(case, answer, form, gap):
    expected_from_input = _derived_answer(form) if form is not None else None
    reference = _same(case["answer"], answer)
    faithful = _same(expected_from_input, answer)
    if reference:
        status = "passed" if faithful or expected_from_input is None else "recovered"
    elif not faithful:
        status = "processing_error"
    elif gap and _same(expected_from_input, _derived_answer(case["linguistics_reference"])):
        status = "information_gap"
    else:
        status = "propagated"
    return {"status": status, "reference_match": reference, "input_match": faithful,
            "reference_differences": {} if reference else l_to_a.condition_differences(case["answer"], answer),
            "input_differences": ({} if faithful or expected_from_input is None
                                  else l_to_a.condition_differences(expected_from_input, answer))}


def _trace_planning(case, plan, answer):
    against_reference = planning.assess_plan(case, plan)
    executable = against_reference["replay_failure"] is None
    submitted = against_reference["submitted"]
    reference = against_reference["score"]["passed"]
    faithful = None
    if answer is not None:
        faithful = planning.assess_plan({**case, "answer": answer}, plan)["score"]["passed"]
    if reference:
        status = "passed" if faithful in (True, None) else "recovered"
    elif not executable:
        status = "not_executable"
    elif not submitted:
        status = "not_submitted"
    elif faithful is False:
        status = "processing_error"
    else:
        status = "propagated"
    return {"status": status, "reference_match": reference, "input_match": faithful,
            "executable": executable, "submitted": submitted,
            "replay_failure": against_reference["replay_failure"],
            "reference_differences": against_reference["score"]["errors"]}


def trace_case(case, record, *, nlu_stage):
    """Trace one stored Staged E2E result. ``case`` is the benchmark case it was graded with."""
    stages = record.get("stages") or {}
    outputs = {name: (stages.get(name) or {}).get("normalized_answer") for name in STAGES}
    gap = information_gap(case, nlu_stage)
    case = {**case, "linguistics_reference": case["linguistics"][nlu_stage]}
    traced = {}
    for name in STAGES:
        if outputs[name] is None:
            traced[name] = {**_missing(record, name), "reference_match": False, "input_match": None}
            continue
        if name == "nlu":
            traced[name] = _trace_nlu(case, outputs["nlu"], nlu_stage)
        elif name == "reasoning":
            traced[name] = _trace_reasoning(case, outputs["reasoning"], outputs["nlu"], gap)
        else:
            traced[name] = _trace_planning(case, outputs["planning"], outputs["reasoning"])
    first = next((name for name in STAGES if not traced[name]["reference_match"]), None)
    stored = record.get("score") or {}
    final = traced["planning"]["reference_match"]
    return {"case_id": record["case_id"], "trace_version": TRACE_VERSION, "input_stage": nlu_stage,
            "termination": record.get("termination"), "information_gap": gap,
            "stored_final": {"passed": bool(stored.get("passed")), "status": stored.get("status"),
                             "failed_stage": record.get("failed_stage")},
            "final_consistent": final == bool(stored.get("passed")) or record.get("termination") != "finished",
            "first_mismatch": first, "first_mismatch_status": traced[first]["status"] if first else None,
            "stages": traced}


def _rate(part, whole):
    return {"count": part, "of": whole, "rate": round(part / whole, 4) if whole else None}


def summarize(traces):
    """First mismatch, conditional success, propagation and recovery over traced cases."""
    finished = [t for t in traces if t["termination"] == "finished"]
    summary = {"trace_version": TRACE_VERSION, "cases": len(traces), "finished": len(finished),
               "unfinished": dict(Counter(t["termination"] for t in traces if t["termination"] != "finished")),
               "final_consistent": all(t["final_consistent"] for t in traces),
               "information_gap": sum(bool(t["information_gap"]) for t in traces),
               "first_mismatch": dict(Counter(f"{t['first_mismatch'] or 'none'}:{t['first_mismatch_status'] or 'passed'}"
                                              for t in traces)),
               "stage_status": {name: dict(Counter(t["stages"][name]["status"] for t in traces)) for name in STAGES},
               "groups": {}}
    groups = {"all": traces, "without_information_gap": [t for t in traces if not t["information_gap"]],
              "information_gap": [t for t in traces if t["information_gap"]]}
    for label, group in groups.items():
        rows = {}
        for earlier, later, field in TRANSITIONS:
            reached = [t for t in group if t["stages"][later]["status"] != "not_reached"]
            right = [t for t in reached if t["stages"][earlier].get(field)]
            wrong = [t for t in reached if not t["stages"][earlier].get(field)]
            key = f"{earlier}->{later}" + ("" if field == "reference_match" else " (L meaning)")
            rows[key] = {
                "success_given_previous_success": _rate(sum(t["stages"][later]["reference_match"] for t in right), len(right)),
                "success_given_previous_failure": _rate(sum(t["stages"][later]["reference_match"] for t in wrong), len(wrong)),
                "propagation": _rate(sum(not t["stages"][later]["reference_match"] for t in wrong), len(wrong)),
                "recovery": _rate(sum(t["stages"][later]["reference_match"] for t in wrong), len(wrong)),
                "later_status_given_previous_failure": dict(Counter(t["stages"][later]["status"] for t in wrong)),
                "later_status_given_previous_success": dict(Counter(t["stages"][later]["status"] for t in right)),
            }
        rows["final"] = _rate(sum(t["stages"]["planning"]["reference_match"] for t in group), len(group))
        summary["groups"][label] = rows
    return summary
