"""Draw the English 100 from the wiki data and write its authored fields, then rebuild the rest.

    python scripts/select_english100.py

Writes ``data/english100/benchmark_cases.jsonl`` (question, source, answer, review per case)
and ``data/english100/selection.json`` (pool counts, quotas, exclusions and the reserve
orders of each tier), then runs the English 100 rebuild. Case numbers follow a round-robin
over the tiers, so cases 1-50 and 51-100 hold each tier almost equally.

Kept orders retain their case numbers, labels and approved L/A. A reserve order of the
same original tier takes the number of a dropped case:

    python scripts/select_english100.py --drop 12:0 --reason "too easy to understand"
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from pizzabench import english100_selection as selection, wiki_orders
from pizzabench.data_io import read_jsonl
from pizzabench.english100 import (DATA, difficulty_record, has_edited_linguistics, rebuild, resolve_edits,
                                   review_approved, validate_review, write_json)
from pizzabench.english100_linguistics import DRAFTS

REVIEW = {"status": "draft", "linguistics_status": "draft", "answer_status": "draft", "execution_status": "draft",
          "reviewer": "", "notes": "", "flags": []}


def reserve_view(item):
    return {"wiki_key": item["key"], "ocs": item["ocs"], "recipe": item["recipe"], "order_text": item["order_text"]}


def order_fields(item, data):
    question = {"language": "en", "order_text": item["order_text"], "clarification_text": item["clarification_text"]}
    source = {"wiki_key": item["key"], "wiki_page": "List_of_orders",
              "wiki_revision": data["source"]["pages"]["wiki/List_of_orders"],
              "category": item["category"], "section": item["section"], "recipe": item["recipe"],
              "note": item["note"], "cuts": item["cuts"], "bake": item["bake"]}
    return question, source


def has_review_work(row):
    labels = (row["question"].get("difficulty") or {}).get("lcs") or {}
    return (review_approved(row, "linguistics") or review_approved(row, "answer")
            or bool(row["review"].get("reviewer")) or any(labels.values()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=DATA)
    parser.add_argument("--drop", nargs="*", default=[], help="wiki keys (entry:order) of selected cases to replace")
    parser.add_argument("--reason", default="", help="why the dropped cases are replaced")
    parser.add_argument("--keep-edited", nargs="+", default=[], metavar="ID",
                        help="Keep unapproved L/A that differ from the generated values: case IDs or all")
    parser.add_argument("--use-generated", nargs="+", default=[], metavar="ID",
                        help="Replace those unapproved L/A with the current draft and wiki A: case IDs or all")
    options = parser.parse_args(argv)
    data = wiki_orders.load()
    record_path = options.output / "selection.json"
    record = json.loads(record_path.read_text(encoding="utf-8")) if record_path.exists() else {}
    dropped = dict(record.get("dropped", {}))
    pool = list(selection.candidates(data))
    previous = {}
    target = options.output / "benchmark_cases.jsonl"
    if target.exists():
        previous = {row["source"]["wiki_key"]: row for row in read_jsonl(target) if "source" in row}
    for row in previous.values():
        try:
            validate_review(row.get("review"))
        except (KeyError, ValueError) as exc:
            print(f"{row['id']}: {exc}\nNo files were changed.", file=sys.stderr)
            return 2
    if previous:
        current = set(previous)
    else:
        current = {item["key"] for items in selection.select(pool, dropped=dropped)[0].values() for item in items}
    requested = list(dict.fromkeys(options.drop))
    unknown = [key for key in requested if key not in current and key not in dropped]
    if unknown:
        keys_by_id = {row["id"]: key for key, row in previous.items()}
        for key in unknown:
            hint = f" ({key} is a case ID; its wiki key is {keys_by_id[key]})" if key in keys_by_id else ""
            print(f"Not a currently selected wiki_key: {key}{hint}", file=sys.stderr)
        print("No files were changed.", file=sys.stderr)
        return 2
    for key in requested:
        if key not in current:
            print(f"Already replaced: {key}. The recorded reason is kept: {dropped[key]!r}")
    new_drops = [key for key in requested if key in current]
    if requested and not new_drops and not (options.keep_edited or options.use_generated):
        print("Nothing to replace. No files were changed.")
        return 0
    dropped.update({key: options.reason for key in new_drops})
    chosen, reserves = selection.select(pool, dropped=dropped)
    ordered = selection.interleave(chosen)
    if previous:
        kept = {item["key"] for item in ordered}
        original_tiers = {item["wiki_key"]: item["ocs"] for item in record.get("selected", [])}
        freed = {}
        for key, row in previous.items():
            if key not in kept:
                tier = original_tiers.get(key, row["question"]["difficulty"]["ocs"])
                freed.setdefault(tier, []).append(int(row["id"].rsplit("_", 1)[-1]))
        freed = {tier: sorted(ids) for tier, ids in freed.items()}
        numbers = {item["key"]: int(previous[item["key"]]["id"].rsplit("_", 1)[-1])
                   for item in ordered if item["key"] in previous}
        for item in ordered:
            if item["key"] not in numbers:
                numbers[item["key"]] = freed[item["ocs"]].pop(0)
    else:
        numbers = {item["key"]: position for position, item in enumerate(ordered, 1)}
    ordered.sort(key=lambda item: numbers[item["key"]])
    conflicts, reordered = {}, set()
    for item in ordered:
        old = previous.get(item["key"])
        if old is None:
            continue
        question, source = order_fields(item, data)
        changed = old["source"] != source or any(old["question"].get(key) != value for key, value in question.items())
        reasons = []
        if not review_approved(old, "answer") and old["answer"] != item["answer"]:
            reasons.append("unapproved A differs from the wiki recipe")
        if item["key"] in DRAFTS and has_edited_linguistics(old):
            reasons.append("unapproved L differs from the current draft")
        if changed:
            reordered.add(old["id"])
            if reasons or has_review_work(old):
                reasons.insert(0, "the order or its source changed, so the saved review cannot be carried over")
        if reasons:
            conflicts[old["id"]] = reasons
    try:
        decisions = resolve_edits(conflicts, options.keep_edited, options.use_generated)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    stale = sorted(case_id for case_id in reordered if decisions.get(case_id) == "keep")
    if stale:
        print("These orders changed and cannot keep earlier values; name them with --use-generated: "
              + ", ".join(stale) + "\nNo files were changed.", file=sys.stderr)
        return 2
    rows = []
    for item in ordered:
        number = numbers[item["key"]]
        old = previous.get(item["key"], {})
        question, source = order_fields(item, data)
        if old and old["id"] in reordered:
            old = {}
        decision = decisions.get(old.get("id"))
        keep_answer = bool(old) and (review_approved(old, "answer") or decision == "keep")
        answer = old["answer"] if keep_answer else item["answer"]
        question["difficulty"] = difficulty_record(answer, old.get("question", {}).get("difficulty"))
        row = {"id": f"en100_{number:03d}", "question": question, "source": source,
               "answer": answer, "review": old.get("review", dict(REVIEW))}
        if "linguistics" in old and (review_approved(old, "linguistics") or decision != "generated"):
            row["linguistics"] = old["linguistics"]
        rows.append(row)
    missing = [r["source"]["wiki_key"] for r in rows
               if not review_approved(r, "linguistics") and r["source"]["wiki_key"] not in DRAFTS]
    if missing:
        print("Write L drafts in pizzabench/english100_linguistics.py for:", ", ".join(missing))
        print("No files were changed. Then repeat the selection command to rebuild the dataset.")
        return 1
    try:
        cases = rebuild(options.output, progress=lambda n: print(f"\r{n}/{len(rows)}", end="", flush=True),
                        authored=rows, keep_edited="all")
    except ValueError as exc:
        print(f"\n{exc}\nNo files were changed.", file=sys.stderr)
        return 2
    pool_entries = {}
    for item in pool:
        if item["key"] not in selection.EXCLUDED:
            pool_entries.setdefault(item["ocs"], set()).add(item["entry"])
    write_json(record_path, {
        "seed": selection.SEED, "quotas": selection.QUOTAS,
        "pool": {"orders": dict(Counter(i["ocs"] for i in pool if i["key"] not in selection.EXCLUDED)),
                 "wiki_recipes": {t: len(v) for t, v in pool_entries.items()}},
        "rule": "One order per wiki recipe, taken in seeded shuffle order until each structure tier fills its quota. "
                "Reserves continue the same order and can replace a case of the same tier.",
        "excluded": selection.EXCLUDED,
        "dropped": dropped,
        "selected": [{"id": r["id"], "wiki_key": r["source"]["wiki_key"], "ocs": i["ocs"]}
                     for r, i in zip(rows, ordered)],
        "reserves": {t: [reserve_view(i) for i in items] for t, items in reserves.items()},
    })
    print(f"\nSelected and rebuilt {len(cases)} cases: {dict(Counter(c['question']['difficulty']['ocs'] for c in cases))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
