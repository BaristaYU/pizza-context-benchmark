"""Rebuild the English 100 references from the order, answer and review record.

``benchmark_cases.jsonl`` holds the authored part of each case: the question, the wiki
source it was taken from, the answer, the review record and any approved L. ``rebuild``
uses the L drafts in ``english100_linguistics`` for orders still under review. It generates
the initial state, reference plan and replay, difficulty record and task inputs.
"""

from copy import deepcopy
import json
import math
from pathlib import Path
import sys

from .data_io import read_jsonl, write_jsonl
from .english100_linguistics import DRAFTS, NOTES as REVIEW_NOTES, draft as linguistics_draft
from .game import run_plan
from .kitchen import GUIDE_POINTS, Kitchen, VERSION
from .l_to_a import answer_from_form, same_answer
from .linguistics_form import STAGES, validate as validate_form
from .reasoning import validate_answer
from .structure_difficulty import ocs, tier
from .task_inputs import build_task_input


DATASET_VERSION = "english100-v3"
DATA = Path(__file__).resolve().parents[1] / "data" / "english100"
TOPPINGS = ("pepperoni", "sausage", "mushroom", "olive", "onion", "bell_pepper", "anchovy", "basil", "bacon",
            "ham", "pineapple", "shrimp", "corn", "chicken", "eggplant", "jalapeno", "garlic", "tomato",
            "avocado", "truffle", "fig", "zucchini", "artichoke", "pumpkin", "duck", "peach", "apple", "scallop")
REFERENCE_DEFAULTS = {"dough": "regular", "sauce_if_any": "tomato", "bake": "normal", "cuts": 6,
                      "topping_pieces_whole": 16, "topping_pieces_half": 8}


def write_json(path, value):
    with Path(path).open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def make_initial_state():
    inventory = {"dough": {"regular": 100, "wheat": 100}, "sauce": {"tomato": 100, "pesto": 100},
                 "cheese": 100, "topping": {name: 100 for name in TOPPINGS}}
    return Kitchen(inventory=inventory, oven_seconds=6).snapshot()


def plan_from_answer(answer, state):
    """Choose one admissible composition; defaults here never strengthen A."""
    chosen = answer.get("alternatives", [answer])[0]
    plan = []

    def add(tool, **args):
        plan.append({"tool": tool, "args": args})
    for index, pizza in enumerate(chosen["pizzas"], state["next_pizza_id"]):
        add("create", dough=pizza.get("dough", "regular"))
        add("spread", pizza=index)
        sauce_regions = pizza.get("sauce_placement", {})
        for sauce in pizza.get("sauce", sauce_regions):
            concrete = "tomato" if sauce == "any" else sauce
            add("fill", pizza=index, item="sauce", kind=concrete, region=sauce_regions.get(sauce, "whole"))
        if pizza.get("cheese", "cheese_placement" in pizza):
            add("fill", pizza=index, item="cheese", region=pizza.get("cheese_placement", "whole"))
        topping_regions = pizza.get("topping_placement", {})
        topping_counts = pizza.get("topping_counts", {})
        for kind in pizza.get("toppings", topping_regions | topping_counts):
            region = topping_regions.get(kind, "whole")
            quantity = topping_counts.get(kind, 16 if region == "whole" else 8)
            if isinstance(quantity, dict):
                if quantity.keys() <= {"min", "max"}:
                    quantity = max(quantity.get("min", 1), min(quantity.get("max", 16), 16))
                else:
                    raise ValueError("Reference planner needs integer or range quantities")
            if type(quantity) is not int or quantity < 0:
                raise ValueError("A topping quantity must be a nonnegative integer")
            if quantity == 0:
                continue
            guides = [p for p in GUIDE_POINTS if region == "whole" or (p[0] < 0) == (region == "left")]
            if quantity == len(guides):
                points = guides
            else:
                base = math.pi / 2 if region == "left" else -math.pi / 2
                sweep = 2 * math.pi if region == "whole" else math.pi
                points = [(round(.6 * math.cos(base + (j + .5) * sweep / quantity), 6),
                           round(-.6 * math.sin(base + (j + .5) * sweep / quantity), 6)) for j in range(quantity)]
            add("place_toppings", pizza=index, kind=kind, points=[[x, y] for x, y in points])
        for _ in range(2 if pizza.get("bake") == "well_done" else 1):
            add("bake", pizza=index)
        slices = pizza.get("cuts", 6)
        if type(slices) is not int or slices < 0 or slices % 2:
            raise ValueError("The current cutter supports zero or even slice counts")
        for j in range(slices // 2):
            add("cut", pizza=index, angle=round(-90 + j * 360 / slices, 6))
        add("serve", pizza=index)
    return plan


def compact_execution(execution):
    """Retain actual calls and final physics; summarize repeated pizza responses."""
    value = deepcopy(execution)
    for entry in value["trace"]:
        response = entry.get("result")
        if isinstance(response, dict) and "pieces" in response and "id" in response:
            entry["result"] = {k: response[k] for k in ("id", "stage", "location")}
    return value


def complete_case(case):
    """Add the reference T and E to a case with Q, S, L and A, checking that E satisfies A."""
    value = deepcopy(case)
    value["tool_calling"] = plan_from_answer(value["answer"], value["state"])
    report = run_plan(value, value["tool_calling"])
    if not report["score"]["passed"] or any(not t["ok"] for t in report["execution"]["trace"]):
        raise ValueError(f"Reference execution failed: {value['id']}: {report['score']}")
    value["execution"] = compact_execution(report["execution"])
    value["reference_evaluation"] = report["evaluation"]
    return value


def difficulty_record(answer, previous=None):
    """Structure difficulty from A, and the understanding difficulty that annotators label.

    ``lcs`` keeps the labels for the first utterance and after the clarification; they stay
    null until the team's labels are merged."""
    score = ocs(answer)
    lcs = (previous or {}).get("lcs") or {"initial": None, "clarified": None}
    return {"ocs": tier(answer), "ocs_level": score["level"], "ocs_raw": score["raw"],
            "ocs_breakdown": score["breakdown"], "lcs": lcs}


REVIEW_STATUSES = ("draft", "approved")
REVIEW_STATUS_FIELDS = ("status", "linguistics_status", "answer_status", "execution_status")
REVIEW_FIELDS = (*REVIEW_STATUS_FIELDS, "reviewer", "notes", "flags")


class EditConflict(ValueError):
    pass


def review_approved(case, field):
    review = case.get("review", {})
    return review.get(f"{field}_status", review.get("status")) == "approved"


def validate_review(review):
    if not isinstance(review, dict):
        raise ValueError("review must be an object")
    unknown = sorted(set(review) - set(REVIEW_FIELDS))
    if unknown:
        raise ValueError("Unknown review field: " + ", ".join(unknown))
    if "status" not in review:
        raise ValueError("review.status is required")
    for field in REVIEW_STATUS_FIELDS:
        if field in review and review[field] not in REVIEW_STATUSES:
            raise ValueError(f"review.{field} must be 'draft' or 'approved', got {review[field]!r}")
    pending = [field for field in ("linguistics_status", "answer_status") if review.get(field) == "draft"]
    if review["status"] == "approved" and pending:
        raise ValueError("review.status is 'approved' but " + ", ".join(f"review.{field}" for field in pending)
                         + " is 'draft'")


def draft_forms(key):
    return dict(zip(STAGES, linguistics_draft(key)))


def has_edited_linguistics(row):
    stored = row.get("linguistics")
    if stored is None or review_approved(row, "linguistics"):
        return False
    key = row["source"]["wiki_key"]
    return key not in DRAFTS or stored != draft_forms(key)


def checked_forms(forms, label):
    if not isinstance(forms, dict) or set(forms) != set(STAGES):
        raise ValueError(f"{label} needs initial and clarified forms")
    return {stage: validate_form(forms[stage]) for stage in STAGES}


def resolve_edits(conflicts, keep_edited=(), use_generated=()):
    keep, generated = ({value} if isinstance(value, str) else set(value or ())
                       for value in (keep_edited, use_generated))
    if keep & generated:
        raise ValueError("--keep-edited and --use-generated both name: " + ", ".join(sorted(keep & generated)))
    unused = sorted((keep | generated) - {"all"} - set(conflicts))
    if unused:
        raise ValueError("There is no unapproved edit to resolve for: " + ", ".join(unused))
    decisions = {}
    for case_id in conflicts:
        named = "keep" if case_id in keep else "generated" if case_id in generated else None
        decisions[case_id] = named or ("keep" if "all" in keep else "generated" if "all" in generated else None)
    unresolved = [case_id for case_id, decision in decisions.items() if decision is None]
    if unresolved:
        listed = "".join(f"\n  {case_id}: {'; '.join(conflicts[case_id])}" for case_id in unresolved)
        raise EditConflict("Unapproved values differ from the generated ones. No files were changed." + listed
                           + "\nSet the review status to 'approved', keep them as unapproved candidates with "
                             "--keep-edited <ids|all>, or replace them with --use-generated <ids|all>.")
    return decisions


def case_from_authored(row, decision=None):
    key = row["source"]["wiki_key"]
    question = {k: row["question"][k] for k in ("language", "order_text", "clarification_text")}
    answer = row["answer"]
    review = deepcopy(row["review"])
    review.setdefault("notes", REVIEW_NOTES.get(key, ""))
    try:
        validate_review(row["review"])
        if review_approved(row, "linguistics"):
            forms = checked_forms(row.get("linguistics"), "Approved L")
        elif decision == "keep" and row.get("linguistics") is not None:
            forms = checked_forms(row["linguistics"], "A kept L candidate")
        elif decision != "generated" and has_edited_linguistics(row):
            raise EditConflict("Unapproved L differs from the current draft")
        else:
            forms = draft_forms(key)
        if review_approved(row, "answer"):
            validate_answer(answer)
            if review_approved(row, "linguistics") and not same_answer(answer_from_form(forms["clarified"]), answer):
                raise ValueError("Approved clarified L and A disagree")
    except (KeyError, ValueError) as exc:
        raise ValueError(f"{row['id']}: {exc}") from exc
    question["difficulty"] = difficulty_record(answer, row["question"].get("difficulty"))
    return complete_case({"id": row["id"], "environment_version": VERSION, "question": question,
                          "source": deepcopy(row["source"]), "state": make_initial_state(),
                          "linguistics": forms, "answer": answer, "review": review})


def derived_files(authored, progress=None, *, keep_edited=(), use_generated=()):
    conflicts = {}
    for row in authored:
        try:
            validate_review(row.get("review"))
            if has_edited_linguistics(row):
                conflicts[row["id"]] = ["unapproved L differs from the current draft"]
        except (KeyError, ValueError) as exc:
            raise ValueError(f"{row['id']}: {exc}") from exc
    decisions = resolve_edits(conflicts, keep_edited, use_generated)
    cases = []
    for row in authored:
        cases.append(case_from_authored(row, decisions.get(row["id"])))
        if progress is not None:
            progress(len(cases))
    validation = {"count": len(cases), "outcomes_passed": len(cases),
                  "reference_pizzas": sum(len(c["answer"].get("alternatives", [c["answer"]])[0]["pizzas"]) for c in cases),
                  "reference_actions": sum(len(c["tool_calling"]) for c in cases),
                  "cases": [{"id": c["id"], "outcome_passed": True, "actions": len(c["tool_calling"]),
                             "ocs": c["question"]["difficulty"]["ocs"]} for c in cases]}
    approved_count = sum(case["review"]["status"] == "approved" for case in cases)
    approved = bool(cases) and approved_count == len(cases)
    manifest = {
        "dataset_version": DATASET_VERSION if approved else f"{DATASET_VERSION}-draft",
        "language": "en", "count": len(cases),
        "environment_version": VERSION, "reference_defaults": REFERENCE_DEFAULTS,
        "inventory": "Regular and wheat dough, tomato and pesto sauce, cheese and 28 toppings; 100 units of each.",
        "question_source": "Order and clarification lines from the Good Pizza, Great Pizza wiki (data/wiki); source.wiki_key locates each.",
        "answer_source": "A is the wiki recipe of the order (source.recipe), with slicing and double baking that the order asks for "
                         "(source.cuts, source.bake). The clarified L leads to the same A through data/menu.json.",
        "answer_policy": "Only requirements stated in the order or implied by a named recipe or category are imposed. "
                         "Unspecified cuts, bake, dough and exact topping counts are omitted from Answer. "
                         "Reference defaults apply to T/E only.",
        "execution_trace": "Actual call records with repeated pizza-shaped responses reduced to id/stage/location; "
                           "final_state preserves the full physical state.",
        "difficulty": "question.difficulty holds the order-structure tier computed from A (ocs) and the annotators' "
                      "understanding difficulty before and after the clarification (lcs, null until labelled). "
                      "The cases were drawn 33/33/34 by ocs tier; see selection.json for the pool and reserves.",
        "review_status": "approved" if approved else "draft", "approved_count": approved_count,
    }
    return {"benchmark_cases.jsonl": cases,
            "questions.jsonl": [{"id": c["id"], **c["question"]} for c in cases],
            **task_input_files(cases),
            "validation.json": validation, "manifest.json": manifest}


def task_input_files(cases):
    return {f"inputs/{name}.jsonl": [{"case_id": c["id"], "model_input": build_task_input(c, task, clarified=clarified)}
                                     for c in cases]
            for name, task, clarified in (
                ("nlu_initial", "NLU", False), ("nlu_clarified", "NLU", True),
                ("reasoning_clarified", "Reasoning", True), ("planning", "Planning", False),
                ("tool_use", "Tool Use", False), ("e2e", "E2E", False))}


def rebuild(output=DATA, progress=None, *, authored=None, keep_edited=(), use_generated=()):
    """Regenerate every derived file of the English 100 set from its authored fields."""
    output = Path(output)
    if authored is None:
        authored = read_jsonl(output / "benchmark_cases.jsonl")
    files = derived_files(authored, progress, keep_edited=keep_edited, use_generated=use_generated)
    (output / "inputs").mkdir(parents=True, exist_ok=True)
    for name, value in files.items():
        (write_jsonl if name.endswith(".jsonl") else write_json)(output / name, value)
    return files["benchmark_cases.jsonl"]


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Rebuild the derived English 100 files from Q, L and A")
    parser.add_argument("--output", type=Path, default=DATA)
    parser.add_argument("--keep-edited", nargs="+", default=[], metavar="ID",
                        help="Keep unapproved L that differs from the draft: case IDs or all")
    parser.add_argument("--use-generated", nargs="+", default=[], metavar="ID",
                        help="Replace unapproved L that differs with the current draft: case IDs or all")
    options = parser.parse_args(argv)
    try:
        cases = rebuild(options.output, progress=lambda n: print(f"\r{n}/100", end="", flush=True),
                        keep_edited=options.keep_edited, use_generated=options.use_generated)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"\nRebuilt {len(cases)} cases; every reference execution passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
