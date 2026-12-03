import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from pizzabench.data_io import read_jsonl, write_jsonl
from pizzabench.english100 import draft_forms
from pizzabench.linguistics_form import from_ticks, order_fingerprint

ROOT = Path(__file__).resolve().parents[1]


def fingerprint(case):
    question = case["question"]
    return order_fingerprint(question["order_text"], question.get("clarification_text"))


def entry(case, difficulty=None, *, identified=True, clarified=None):
    value = {"initial": case["linguistics"]["initial"],
             "clarified": clarified or case["linguistics"]["clarified"]}
    if difficulty is not None:
        value["difficulty"] = difficulty
    if identified:
        value["order_fingerprint"] = fingerprint(case)
    return value


def write_result(path, answers, *, annotator="reviewer", format_name="l-annotation-v3"):
    path.write_text(json.dumps({"format": format_name, "annotator": annotator, "answers": answers, "drafts": {}},
                               ensure_ascii=False), encoding="utf-8")
    return path


def earlier_bundle(path, cases):
    questions = [{"number": number, "id": case["id"], "order_text": case["question"]["order_text"],
                  "clarification_text": case["question"].get("clarification_text")}
                 for number, case in enumerate(cases, 1)]
    source = ("raise SystemExit('the bundle is read, never run')\nEMBEDDED = json.loads(%r)\n"
              % json.dumps({"questions": questions}, ensure_ascii=False))
    path.write_text(source, encoding="utf-8")
    return path


def compare(*arguments):
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONUTF8"}
    environment["PYTHONIOENCODING"] = "cp949"
    return subprocess.run([sys.executable, str(ROOT / "scripts/compare_linguistics.py"), *map(str, arguments)],
                          capture_output=True, text=True, encoding="utf-8", env=environment)


class CompareScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = read_jsonl(ROOT / "data/english100/benchmark_cases.jsonl")

    def custom_data(self, directory, count=2):
        cases = [json.loads(json.dumps(case)) for case in self.cases[:count]]
        for case in cases:
            case["question"]["difficulty"]["lcs"] = {"initial": None, "clarified": None}
        data = directory / "review_cases.jsonl"
        write_jsonl(data, cases)
        return data, cases

    def labels(self, data):
        return [case["question"]["difficulty"]["lcs"] for case in read_jsonl(data)]

    def test_report_lists_agreement_differences_and_difficulty(self):
        case = self.cases[0]
        with tempfile.TemporaryDirectory() as folder:
            answer = entry(case, {"initial": "상", "clarified": "하"}, clarified=from_ticks("pepperoni"))
            path = write_result(Path(folder) / "L_결과_alice.json", {case["id"]: answer}, annotator="alice")
            report = Path(folder) / "report.md"
            result = compare(path, "--output", report)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("draft vs alice: initial 1/1, clarified 0/1", result.stdout)
            text = report.read_text(encoding="utf-8")
            self.assertIn("pepperoni", text)
            self.assertIn("① 첫 말: 하 0개, 중 0개, 상 1개", text)
            self.assertIn("| 상 | 1 | 0 | 0 |", text)
            self.assertIn(f"| {case['question']['difficulty']['ocs']} | 0 | 0 | 1 | 1 |", text)

    def test_labels_are_stored_in_the_data(self):
        case = self.cases[0]
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "english100"
            shutil.copytree(ROOT / "data/english100", data)
            dataset = data / "benchmark_cases.jsonl"
            rows = read_jsonl(dataset)
            rows[0]["linguistics"]["initial"] = from_ticks(": olive")
            rows[0]["review"]["linguistics_status"] = "approved"
            write_jsonl(dataset, rows)
            path = write_result(Path(folder) / "L_결과_bob.json",
                                {case["id"]: entry(case, {"initial": "중", "clarified": "하"})}, annotator="bob")
            result = compare(path, "--data", dataset, "--write-difficulty")
            self.assertEqual(result.returncode, 0, result.stderr)
            stored = read_jsonl(dataset)[0]
        self.assertEqual(stored["question"]["difficulty"]["lcs"], {"initial": "중", "clarified": "하"})
        self.assertEqual(stored["linguistics"]["initial"], rows[0]["linguistics"]["initial"])

    def test_storing_labels_keeps_an_unreviewed_l_candidate(self):
        case = self.cases[1]
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "english100"
            shutil.copytree(ROOT / "data/english100", data)
            dataset = data / "benchmark_cases.jsonl"
            rows = read_jsonl(dataset)
            rows[0]["review"].update(status="draft", linguistics_status="draft", answer_status="draft")
            rows[1]["review"].update(status="draft", linguistics_status="draft", answer_status="draft")
            rows[1]["linguistics"] = draft_forms(rows[1]["source"]["wiki_key"])
            candidate = {"initial": from_ticks(": olive"), "clarified": from_ticks(": fig")}
            rows[0]["linguistics"] = candidate
            write_jsonl(dataset, rows)
            path = write_result(Path(folder) / "L_결과_bob.json",
                                {case["id"]: entry(case, {"initial": "상", "clarified": "중"})})
            result = compare(path, "--data", dataset, "--write-difficulty")
            self.assertEqual(result.returncode, 0, result.stderr)
            stored = read_jsonl(dataset)
        self.assertEqual(stored[0]["linguistics"], candidate)
        self.assertEqual(stored[0]["review"], rows[0]["review"])
        self.assertEqual(stored[1]["question"]["difficulty"]["lcs"], {"initial": "상", "clarified": "중"})

    def test_a_partial_difficulty_label_can_be_saved_to_a_custom_file(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            data, cases = self.custom_data(directory, 1)
            annotation = write_result(directory / "review.json", {cases[0]["id"]: entry(cases[0], {"initial": "중"})})
            report = directory / "summary.md"
            result = compare(annotation, "--data", data, "--output", report, "--write-difficulty")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.labels(data), [{"initial": "중", "clarified": None}])
            self.assertIn("① 첫 말: 하 0개, 중 1개, 상 0개", report.read_text(encoding="utf-8"))
            self.assertFalse((directory / "benchmark_cases.jsonl").exists())

    def test_answers_for_an_order_that_left_the_case_id_are_not_attached(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            data, cases = self.custom_data(directory)
            both = {case["id"]: entry(case, {"initial": "상", "clarified": "상"}) for case in cases}
            annotation = write_result(directory / "L_결과_a.json", both, annotator="a")
            replaced = json.loads(json.dumps(cases))
            replaced[0]["question"]["order_text"] = "A different order now holds this number."
            replaced[1]["question"]["clarification_text"] += " And something new."
            write_jsonl(data, replaced)
            report = directory / "report.md"
            result = compare(annotation, "--data", data, "--output", report, "--write-difficulty")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("draft vs a: initial 0/0, clarified 0/0", result.stdout)
            self.assertEqual(self.labels(data), [{"initial": None, "clarified": None}] * 2)
            text = report.read_text(encoding="utf-8")
            self.assertIn(f"교체·변경된 주문이거나 데이터에 없는 문항의 답: {cases[0]['id']}, {cases[1]['id']}", text)
            self.assertNotIn("### " + cases[0]["id"], text)

    def test_results_without_identity_need_the_distributed_tool(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            data, cases = self.custom_data(directory)
            answers = {case["id"]: entry(case, {"initial": "하", "clarified": "중"}, identified=False)
                       for case in cases}
            annotation = write_result(directory / "L_결과_old.json", answers, format_name="l-annotation-v2")
            tool = directory / "distributed"
            tool.mkdir()
            bundle = earlier_bundle(tool / "L_annotator.pyw", cases)
            archive = directory / "distributed.zip"
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.write(bundle, "L_annotator/L_annotator.pyw")
            replaced = json.loads(json.dumps(cases))
            replaced[1]["question"]["order_text"] = "A different order now holds this number."
            write_jsonl(data, replaced)

            result = compare(annotation, "--data", data, "--write-difficulty")
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("--legacy-bundle", result.stdout)
            self.assertEqual(self.labels(data), [{"initial": None, "clarified": None}] * 2)

            for source in (bundle, tool, archive):
                with self.subTest(source=source.name):
                    write_jsonl(data, replaced)
                    result = compare(annotation, "--data", data, "--legacy-bundle", source, "--write-difficulty")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("initial 1/1", result.stdout)
                    self.assertEqual(self.labels(data), [{"initial": "하", "clarified": "중"},
                                                         {"initial": None, "clarified": None}])

    def test_a_tool_that_records_identity_is_not_evidence_for_earlier_results(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import build_l_annotator
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            data, cases = self.custom_data(directory, 1)
            annotation = write_result(directory / "L_결과_old.json",
                                      {cases[0]["id"]: entry(cases[0], {"initial": "하"}, identified=False)})
            _, archive = build_l_annotator.build(directory / "rebuilt", data)
            result = compare(annotation, "--data", data, "--legacy-bundle", archive, "--write-difficulty")
            self.assertEqual(result.returncode, 2)
            self.assertIn("--legacy-bundle", result.stderr)
            self.assertEqual(self.labels(data), [{"initial": None, "clarified": None}])

    def test_conflicting_labels_are_not_decided_by_file_order(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            data, cases = self.custom_data(directory)
            first = write_result(directory / "L_결과_1.json", {
                cases[0]["id"]: entry(cases[0], {"initial": "상", "clarified": "중"})}, annotator="same name")
            second = write_result(directory / "L_결과_2.json", {
                cases[0]["id"]: entry(cases[0], {"initial": "하", "clarified": "중"}),
                cases[1]["id"]: entry(cases[1], {"initial": "하"})}, annotator="same name")
            original = data.read_bytes()
            for order in ((first, second), (second, first)):
                with self.subTest(order=[path.name for path in order]):
                    data.write_bytes(original)
                    report = directory / "report.md"
                    result = compare(*order, "--data", data, "--output", report, "--write-difficulty")
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(self.labels(data), [{"initial": None, "clarified": "중"},
                                                         {"initial": "하", "clarified": None}])
                    text = report.read_text(encoding="utf-8")
                    self.assertIn(f"난이도 충돌(저장하지 않음) · {cases[0]['id']} · initial", text)
                    self.assertIn("same name (2)", text)
            data.write_bytes(original)
            result = compare(first, first, "--data", data, "--write-difficulty")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.labels(data)[0], {"initial": "상", "clarified": "중"})

    def test_an_unknown_difficulty_label_stops_before_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            data, cases = self.custom_data(directory, 1)
            annotation = write_result(directory / "L_결과_a.json", {cases[0]["id"]: entry(cases[0], {"initial": "보통"})})
            original = data.read_bytes()
            result = compare(annotation, "--data", data, "--write-difficulty")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(data.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
