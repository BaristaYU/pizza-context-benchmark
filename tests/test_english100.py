from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pizzabench import english100, english100_selection as selection, wiki_orders
from pizzabench.data_io import read_json, read_jsonl, write_jsonl
from pizzabench.english100 import (EditConflict, case_from_authored, complete_case, draft_forms, make_initial_state,
                                   rebuild, review_approved)
from pizzabench.english100_linguistics import DRAFTS
from pizzabench.game import GameSession
from pizzabench.game_orders import load_orders
from pizzabench.l_to_a import answer_from_form, same_answer
from pizzabench.linguistics_form import from_ticks, validate
from pizzabench.reasoning import validate_answer
from pizzabench.task_inputs import build_task_input
from scripts import select_english100


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/english100"


def snapshot(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes()
            for path in sorted(Path(folder).rglob("*")) if path.is_file()}


def as_draft(case):
    value = deepcopy(case)
    value["linguistics"] = draft_forms(value["source"]["wiki_key"])
    value["review"].update(status="draft", linguistics_status="draft", answer_status="draft")
    return value


def reviewed_copy(case):
    revised = deepcopy(case)
    revised["linguistics"] = {"initial": from_ticks(": olive"), "clarified": from_ticks("slices_4 : pepperoni sausage")}
    revised["answer"] = answer_from_form(revised["linguistics"]["clarified"])
    revised["review"].update(status="approved", linguistics_status="approved", answer_status="approved",
                             reviewer="test-reviewer", notes="Team decision")
    revised["question"]["difficulty"]["lcs"] = {"initial": "중", "clarified": "하"}
    return revised


class English100Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = read_jsonl(DATA / "benchmark_cases.jsonl")
        cls.drafts = [as_draft(case) for case in cls.cases]

    def test_rebuild_reproduces_every_stored_file(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "english100"
            shutil.copytree(DATA, target)
            rebuild(target)
            for path in sorted(DATA.rglob("*.json*")):
                with self.subTest(file=path.name):
                    self.assertEqual(path.read_bytes(), (target / path.relative_to(DATA)).read_bytes())

    def test_cases_hold_only_benchmark_fields(self):
        self.assertEqual([c["id"] for c in self.cases], [f"en100_{n:03d}" for n in range(1, 101)])
        for case in self.cases:
            self.assertEqual(set(case), {"id", "environment_version", "question", "source", "state", "linguistics",
                                         "answer", "review", "tool_calling", "execution", "reference_evaluation"})
            self.assertEqual(set(case["question"]), {"language", "order_text", "clarification_text", "difficulty"})
            self.assertTrue(case["reference_evaluation"]["passed"])

    def test_rebuild_keeps_approved_l_a_and_publishes_review_status(self):
        first = reviewed_copy(self.cases[3])
        second = deepcopy(self.drafts[0])
        second["review"].update(status="draft", linguistics_status="draft", answer_status="draft")
        with TemporaryDirectory() as directory:
            target = Path(directory)
            cases = rebuild(target, authored=[first, second])
            manifest = read_json(target / "manifest.json")
            self.assertEqual((manifest["review_status"], manifest["approved_count"]), ("draft", 1))
            self.assertEqual(cases[0]["linguistics"], first["linguistics"])
            self.assertEqual(cases[0]["answer"], first["answer"])
            self.assertEqual(cases[0]["review"], first["review"])
            self.assertEqual(cases[0]["question"]["difficulty"]["lcs"], {"initial": "중", "clarified": "하"})
            self.assertEqual(cases[0]["execution"]["final_state"]["pizzas"][0]["cuts"], 4)
            self.assertEqual(read_jsonl(target / "inputs/nlu_initial.jsonl")[0]["case_id"], first["id"])
            received_l = read_jsonl(target / "inputs/reasoning_clarified.jsonl")[0]["model_input"]["linguistics"]
            self.assertEqual(received_l, first["linguistics"]["clarified"])

            for field in ("linguistics_status", "answer_status"):
                del cases[1]["review"][field]
            cases[1]["review"]["status"] = "approved"
            write_jsonl(target / "benchmark_cases.jsonl", cases)
            rebuild(target)
            manifest = read_json(target / "manifest.json")
            self.assertEqual((manifest["review_status"], manifest["approved_count"]), ("approved", 2))
            self.assertEqual(manifest["dataset_version"], "english100-v3")
            self.assertEqual(read_jsonl(target / "benchmark_cases.jsonl")[0]["linguistics"], first["linguistics"])

    def test_bad_approved_form_does_not_overwrite_the_source(self):
        case = reviewed_copy(self.cases[3])
        case["linguistics"]["clarified"] = from_ticks(": duck")
        with TemporaryDirectory() as directory:
            target = Path(directory) / "benchmark_cases.jsonl"
            write_jsonl(target, [case])
            before = target.read_bytes()
            with self.assertRaisesRegex(ValueError, f"{case['id']}: Approved clarified L and A disagree"):
                rebuild(target.parent)
            self.assertEqual(target.read_bytes(), before)
            self.assertFalse((target.parent / "manifest.json").exists())

    def test_invalid_review_stops_before_any_file_is_written(self):
        def edit_review(change):
            def apply(row):
                change(row["review"])
            return apply

        invalid = {
            "capitalised status": (edit_review(lambda review: review.update(answer_status="Approved")),
                                   "review.answer_status must be"),
            "misspelled status": (edit_review(lambda review: review.update(status="approve")),
                                  "review.status must be"),
            "misspelled field": (edit_review(lambda review: review.update(linguistic_status="approved")),
                                 "Unknown review field: linguistic_status"),
            "missing status": (edit_review(lambda review: review.pop("status")), "review.status is required"),
            "missing review": (lambda row: row.pop("review"), "review must be an object"),
            "overall approval over a draft L": (edit_review(lambda review: review.update(
                status="approved", linguistics_status="draft", answer_status="approved")),
                "review.linguistics_status is 'draft'"),
            "overall approval over a draft A": (edit_review(lambda review: review.update(
                status="approved", linguistics_status="approved", answer_status="draft")),
                "review.answer_status is 'draft'"),
            "late task input error": (lambda row: row["question"].update(clarification_text=None),
                                      "No clarification"),
        }
        for name, (change, message) in invalid.items():
            for edited in (False, True):
                if edited and name == "late task input error":
                    continue
                rows = deepcopy(self.cases[:2])
                if edited:
                    rows[1]["linguistics"]["initial"] = from_ticks(": olive")
                change(rows[1])
                with self.subTest(name, edited_l=edited), TemporaryDirectory() as directory:
                    target = Path(directory)
                    write_jsonl(target / "benchmark_cases.jsonl", rows)
                    before = snapshot(target)
                    with self.assertRaisesRegex(ValueError, message):
                        rebuild(target)
                    self.assertEqual(snapshot(target), before)
                    self.assertEqual([path.name for path in target.iterdir()], ["benchmark_cases.jsonl"])

    def test_explicit_field_status_wins_over_the_overall_status(self):
        row = {"review": {"status": "approved", "linguistics_status": "draft"}}
        self.assertEqual((review_approved(row, "linguistics"), review_approved(row, "answer")), (False, True))
        overall = {"review": {"status": "approved"}}
        self.assertTrue(review_approved(overall, "linguistics") and review_approved(overall, "answer"))
        fields = {"review": {"status": "draft", "linguistics_status": "approved", "answer_status": "approved"}}
        self.assertTrue(review_approved(fields, "linguistics") and review_approved(fields, "answer"))

    def test_unapproved_l_is_never_replaced_without_a_choice(self):
        rows = deepcopy(self.drafts[:3])
        candidate = {"initial": from_ticks(": olive"), "clarified": from_ticks(": fig")}
        rows[1]["linguistics"] = candidate
        case_id = rows[1]["id"]
        with self.assertRaisesRegex(ValueError, f"{case_id}: Unapproved L differs"):
            case_from_authored(rows[1])
        with TemporaryDirectory() as directory:
            target = Path(directory)
            write_jsonl(target / "benchmark_cases.jsonl", rows)
            before = snapshot(target)
            with self.assertRaisesRegex(EditConflict, case_id):
                rebuild(target)
            for options in ({"keep_edited": [rows[0]["id"]]}, {"keep_edited": "all", "use_generated": "all"},
                            {"keep_edited": [case_id], "use_generated": [case_id]}):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    rebuild(target, **options)
            self.assertEqual(snapshot(target), before)

            kept = rebuild(target, keep_edited=[case_id])
            self.assertEqual(kept[1]["linguistics"], candidate)
            self.assertEqual(kept[1]["review"], rows[1]["review"])
            stored = read_jsonl(target / "inputs/reasoning_clarified.jsonl")[1]["model_input"]["linguistics"]
            self.assertEqual(stored, candidate["clarified"])
            replaced = rebuild(target, use_generated="all")
            self.assertEqual(replaced[1]["linguistics"], self.drafts[1]["linguistics"])

    def test_draft_updates_new_cases_and_partial_approval(self):
        rows = deepcopy(self.drafts[:3])
        del rows[2]["linguistics"]
        key = rows[0]["source"]["wiki_key"]
        with TemporaryDirectory() as directory, patch.dict(DRAFTS, {key: ((": olive",), (": olive",))}):
            target = Path(directory)
            with self.assertRaisesRegex(EditConflict, rows[0]["id"]):
                rebuild(target, authored=rows)
            self.assertEqual(list(target.iterdir()), [])
            cases = rebuild(target, authored=rows, use_generated=[rows[0]["id"]])
        self.assertEqual(cases[0]["linguistics"]["initial"], from_ticks(": olive"))
        self.assertEqual(cases[2]["linguistics"], self.drafts[2]["linguistics"])

        only_l, only_a = deepcopy(self.drafts[:2])
        only_l["linguistics"] = {"initial": from_ticks(": fig"), "clarified": from_ticks(": duck")}
        only_l["review"]["linguistics_status"] = "approved"
        only_a["review"]["answer_status"] = "approved"
        with TemporaryDirectory() as directory:
            cases = rebuild(directory, authored=[only_l, only_a])
        self.assertEqual(cases[0]["linguistics"], only_l["linguistics"])
        self.assertEqual(cases[1]["linguistics"], self.drafts[1]["linguistics"])

    def test_rebuild_command_explains_a_conflict_and_how_to_resolve_it(self):
        rows = deepcopy(self.drafts[:1])
        rows[0]["linguistics"]["initial"] = from_ticks(": olive")
        with TemporaryDirectory() as directory:
            target = Path(directory)
            write_jsonl(target / "benchmark_cases.jsonl", rows)
            before = snapshot(target)
            with redirect_stderr(StringIO()) as errors:
                self.assertEqual(english100.main(["--output", str(target)]), 2)
            self.assertIn("--keep-edited", errors.getvalue())
            self.assertIn(rows[0]["id"], errors.getvalue())
            self.assertEqual(snapshot(target), before)
            with redirect_stdout(StringIO()):
                self.assertEqual(english100.main(["--output", str(target), "--keep-edited", "all"]), 0)
            self.assertEqual(read_jsonl(target / "benchmark_cases.jsonl")[0]["linguistics"], rows[0]["linguistics"])

    def test_selection_keeps_unapproved_edits_only_on_request(self):
        rows = deepcopy(self.drafts)
        rows[0]["linguistics"]["initial"] = from_ticks(": olive")
        rows[1]["answer"]["pizzas"][0]["cuts"] = 8
        first, second, third = (rows[index]["id"] for index in range(3))
        with TemporaryDirectory() as directory:
            target = Path(directory) / "english100"
            shutil.copytree(DATA, target)
            write_jsonl(target / "benchmark_cases.jsonl", rows)

            def run(*options):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors:
                    return select_english100.main(["--output", str(target), *options]), errors.getvalue()

            before = snapshot(target)
            code, errors = run()
            self.assertEqual(code, 2)
            self.assertIn(f"{first}: unapproved L", errors)
            self.assertIn(f"{second}: unapproved A", errors)
            self.assertEqual(snapshot(target), before)

            typo = deepcopy(rows)
            typo[2]["answer"]["pizzas"][0]["cuts"] = 4
            typo[2]["review"]["answer_status"] = "Approved"
            write_jsonl(target / "benchmark_cases.jsonl", typo)
            before = snapshot(target)
            code, errors = run("--use-generated", "all")
            self.assertEqual(code, 2)
            self.assertIn(f"{third}: review.answer_status", errors)
            self.assertEqual(snapshot(target), before)

            write_jsonl(target / "benchmark_cases.jsonl", rows)
            code, errors = run("--keep-edited", "all")
            self.assertEqual(code, 0, errors)
            after = read_jsonl(target / "benchmark_cases.jsonl")
            self.assertEqual(after[0]["linguistics"], rows[0]["linguistics"])
            self.assertEqual(after[1]["answer"], rows[1]["answer"])
            self.assertEqual([row["review"] for row in after[:2]], [row["review"] for row in rows[:2]])

            code, errors = run("--use-generated", first, "--keep-edited", second)
            self.assertEqual(code, 0, errors)
            after = read_jsonl(target / "benchmark_cases.jsonl")
            self.assertEqual(after[0]["linguistics"], self.drafts[0]["linguistics"])
            self.assertEqual(after[1]["answer"], rows[1]["answer"])

            changed = deepcopy(self.drafts)
            changed[2] = reviewed_copy(changed[2])
            changed[2]["question"]["order_text"] = "The saved review belongs to this older wording."
            write_jsonl(target / "benchmark_cases.jsonl", changed)
            before = snapshot(target)
            for options in ((), ("--keep-edited", "all")):
                with self.subTest(options=options):
                    code, errors = run(*options)
                    self.assertEqual(code, 2)
                    self.assertIn(third, errors)
                    self.assertEqual(snapshot(target), before)
            code, errors = run("--use-generated", third)
            self.assertEqual(code, 0, errors)
            after = read_jsonl(target / "benchmark_cases.jsonl")[2]
            self.assertEqual(after["question"]["order_text"], self.cases[2]["question"]["order_text"])
            self.assertEqual((after["review"]["status"], after["linguistics"], after["answer"]),
                             ("draft", self.drafts[2]["linguistics"], self.drafts[2]["answer"]))

    def test_drop_accepts_only_selected_wiki_keys(self):
        record = read_json(DATA / "selection.json")
        selected = self.cases[4]["source"]["wiki_key"]
        reserve = record["reserves"]["하"][0]["wiki_key"]
        with TemporaryDirectory() as directory:
            target = Path(directory) / "english100"
            shutil.copytree(DATA, target)
            before = snapshot(target)
            for requested in (["en100_005"], [reserve], ["999:9"], [selected, "999:9"]):
                with self.subTest(requested=requested), redirect_stdout(StringIO()), \
                        redirect_stderr(StringIO()) as errors:
                    self.assertEqual(select_english100.main(["--output", str(target), "--drop", *requested]), 2)
                    self.assertEqual(snapshot(target), before)
                    if requested == ["en100_005"]:
                        self.assertIn(f"its wiki key is {selected}", errors.getvalue())

            applied = {**record, "dropped": {reserve: "earlier reason"}}
            (target / "selection.json").write_text(json.dumps(applied, ensure_ascii=False), encoding="utf-8")
            before = snapshot(target)
            with redirect_stdout(StringIO()) as printed:
                self.assertEqual(select_english100.main(["--output", str(target), "--drop", reserve,
                                                         "--reason", "new reason"]), 0)
            self.assertIn("earlier reason", printed.getvalue())
            self.assertEqual(snapshot(target), before)

    def test_question_and_answer_come_from_the_wiki(self):
        data = wiki_orders.load()
        for case in self.cases:
            with self.subTest(case=case["id"]):
                source = case["source"]
                entry_index, order_index = map(int, source["wiki_key"].split(":"))
                entry = data["entries"][entry_index]
                order = entry["orders"][order_index]
                self.assertEqual(case["question"]["order_text"], wiki_orders.plain_text(order["order"]))
                self.assertEqual(case["question"]["clarification_text"], wiki_orders.plain_text(order["clarification"]))
                self.assertEqual(source["recipe"], entry["recipe"])
                count = len(wiki_orders.pizzas(entry["recipe"]))
                expected = wiki_orders.answer(entry["recipe"], cuts=[source["cuts"]] * count, bake=[source["bake"]] * count)
                if review_approved(case, "answer"):
                    validate_answer(case["answer"])
                else:
                    self.assertEqual(case["answer"], expected)

    def test_clarified_l_leads_to_a_through_the_menu(self):
        for case in self.cases:
            with self.subTest(case=case["id"]):
                for stage in ("initial", "clarified"):
                    validate(case["linguistics"][stage])
                if review_approved(case, "linguistics") == review_approved(case, "answer"):
                    self.assertTrue(same_answer(answer_from_form(case["linguistics"]["clarified"]), case["answer"]))

    def test_selection_is_balanced_and_keeps_reserves(self):
        record = read_json(DATA / "selection.json")
        tiers = Counter(item["ocs"] for item in record["selected"])
        self.assertEqual(tiers, selection.QUOTAS)
        self.assertEqual(Counter(item["ocs"] for item in record["selected"][:50]), {"하": 17, "중": 17, "상": 16})
        self.assertEqual([s["wiki_key"] for s in record["selected"]], [c["source"]["wiki_key"] for c in self.cases])
        used = {c["source"]["wiki_key"] for c in self.cases}
        for tier, reserve in record["reserves"].items():
            self.assertTrue(reserve)
            self.assertFalse(used & {r["wiki_key"] for r in reserve})
            self.assertEqual({r["ocs"] for r in reserve}, {tier})
        for case in self.cases:
            labels = case["question"]["difficulty"]["lcs"]
            self.assertEqual(set(labels), {"initial", "clarified"})
            self.assertTrue(set(labels.values()) <= {None, "하", "중", "상"})

    def test_dropping_a_case_keeps_the_other_numbers(self):
        target_case = self.cases[4]
        retained = reviewed_copy(self.cases[3])
        selection_record = read_json(DATA / "selection.json")
        tier = selection_record["selected"][4]["ocs"]
        replacement = selection_record["reserves"][tier][0]["wiki_key"]
        with TemporaryDirectory() as directory:
            target = Path(directory) / "english100"
            shutil.copytree(DATA, target)
            cases_file = target / "benchmark_cases.jsonl"
            source = [*self.cases[:3], retained, *self.cases[4:]]
            write_jsonl(cases_file, source)
            before = cases_file.read_bytes()
            options = ["--output", str(target), "--drop", target_case["source"]["wiki_key"], "--reason", "test"]
            with patch.dict(DRAFTS), redirect_stdout(StringIO()):
                DRAFTS.pop(replacement, None)
                self.assertEqual(select_english100.main(options), 1)
                self.assertEqual(cases_file.read_bytes(), before)
                self.assertEqual(read_json(target / "selection.json"), selection_record)
                DRAFTS[replacement] = ((": olive",), (": olive",))
                self.assertEqual(select_english100.main(options), 0)
                applied = snapshot(target)
                self.assertEqual(select_english100.main([*options[:-1], "a later reason"]), 0)
                self.assertEqual(snapshot(target), applied)
            after = read_jsonl(target / "benchmark_cases.jsonl")
            dropped = read_json(target / "selection.json")["dropped"]
        self.assertEqual(dropped, {**selection_record["dropped"], target_case["source"]["wiki_key"]: "test"})
        changed = [(a["id"], b["id"]) for a, b in zip(self.cases, after) if a["source"]["wiki_key"] != b["source"]["wiki_key"]]
        self.assertEqual(changed, [(target_case["id"], target_case["id"])])
        self.assertEqual(after[4]["source"]["wiki_key"], replacement)
        self.assertEqual(after[4]["question"]["difficulty"]["ocs"], tier)
        self.assertEqual(after[3]["linguistics"], retained["linguistics"])
        self.assertEqual(after[3]["answer"], retained["answer"])
        self.assertEqual(after[3]["review"], retained["review"])

    def test_half_pizza_alternatives_each_execute(self):
        answer = wiki_orders.answer("Cheese + (Tomato Sauce + Pepperoni) + (Sauce + Olive)")
        self.assertEqual(len(answer["alternatives"]), 2)
        for option in answer["alternatives"]:
            case = {"id": "half_test", "question": {"order_text": "test"}, "state": make_initial_state(), "answer": option}
            self.assertTrue(complete_case(case)["reference_evaluation"]["outcome"]["passed"])

    def test_case_state_restored_by_session_and_loader(self):
        orders = {c["id"]: c for c in load_orders(DATA / "benchmark_cases.jsonl")}
        case = deepcopy(self.cases[0])
        case["state"]["inventory"]["topping"]["pumpkin"] = 7
        case["state"]["config"]["oven_seconds"] = 2.5
        session = GameSession(case, oven_seconds=9)
        self.assertEqual(session.initial_state, case["state"])
        session.call("create", {"dough": "wheat"})
        session.reset()
        self.assertEqual(session.observe()["state"], case["state"])
        self.assertEqual(orders[self.cases[0]["id"]]["state"], self.cases[0]["state"])

    def test_task_inputs_are_the_stored_files(self):
        stored = read_jsonl(DATA / "inputs/reasoning_clarified.jsonl")
        self.assertEqual(stored[0]["model_input"], build_task_input(self.cases[0], "Reasoning", clarified=True))
        self.assertIn("menu", stored[0]["model_input"])
        recipes = {c["id"]: c["source"]["recipe"] for c in self.cases}
        for name in ("e2e", "nlu_initial", "nlu_clarified", "reasoning_clarified", "planning", "tool_use"):
            for row in read_jsonl(DATA / f"inputs/{name}.jsonl"):
                self.assertNotIn("source", row["model_input"])
                self.assertNotIn(recipes[row["case_id"]], json.dumps(row["model_input"]))


if __name__ == "__main__":
    unittest.main()
