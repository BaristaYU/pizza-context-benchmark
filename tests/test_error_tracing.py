from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pizzabench import error_tracing
from pizzabench.data_io import read_json, read_jsonl, write_json
from pizzabench.l_to_a import answer_from_form
from pizzabench.linguistics_form import from_ticks
from scripts import trace_staged_e2e

ROOT = Path(__file__).resolve().parents[1]
CASES = {case["id"]: case for case in read_jsonl(ROOT / "data/english100/benchmark_cases.jsonl")}
PEPPERONI, WHEAT_BASIL = CASES["en100_046"], CASES["en100_001"]


def record(case, form, answer, plan, *, stopped_at=None):
    stages = {}
    for name, value in (("nlu", form), ("reasoning", answer), ("planning", plan)):
        if stopped_at == name:
            stages[name] = {"termination": "finished", "score": None, "normalized_answer": None, "stop_reason": "max_tokens"}
            break
        stages[name] = {"termination": "finished", "score": None, "normalized_answer": deepcopy(value)}
    result = {"case_id": case["id"], "termination": "finished", "stages": stages, "failed_stage": stopped_at}
    if stopped_at:
        result["score"] = {"passed": False, "status": "format_error", "errors": ["Invalid JSON"]}
    else:
        from pizzabench import planning
        replay = planning.assess_plan(case, plan)
        result["score"] = replay["score"]
        result["failed_stage"] = None if replay["score"]["passed"] else "execution"
    return result


def reference(case):
    return case["linguistics"]["initial"], case["answer"], case["tool_calling"]


def olive_instead():
    form = from_ticks(": olive")
    answer = answer_from_form(form)
    plan = deepcopy(PEPPERONI["tool_calling"])
    for action in plan:
        if action["tool"] == "place_toppings":
            action["args"]["kind"] = "olive"
    return form, answer, plan


class StageTraceTests(unittest.TestCase):
    def trace(self, case, *outputs, **options):
        return error_tracing.trace_case(case, record(case, *outputs, **options), nlu_stage="initial")

    def test_the_reference_chain_passes_every_stage(self):
        traced = self.trace(PEPPERONI, *reference(PEPPERONI))
        self.assertEqual([traced["stages"][name]["status"] for name in error_tracing.STAGES], ["passed"] * 3)
        self.assertEqual((traced["first_mismatch"], traced["information_gap"], traced["final_consistent"]),
                         (None, False, True))

    def test_a_wrong_l_that_is_processed_faithfully_is_propagated_not_a_processing_error(self):
        traced = self.trace(PEPPERONI, *olive_instead())
        stages = traced["stages"]
        self.assertEqual((stages["nlu"]["status"], stages["reasoning"]["status"], stages["planning"]["status"]),
                         ("mismatch", "propagated", "propagated"))
        self.assertTrue(stages["reasoning"]["input_match"] and stages["planning"]["input_match"])
        self.assertTrue(stages["nlu"]["differences"])
        self.assertEqual(traced["first_mismatch"], "nlu")

    def test_an_a_that_ignores_its_l_is_a_processing_error_with_both_differences(self):
        form, answer, plan = reference(PEPPERONI)
        traced = self.trace(PEPPERONI, form, olive_instead()[1], plan)
        stage = traced["stages"]["reasoning"]
        self.assertEqual((stage["status"], stage["reference_match"], stage["input_match"]),
                         ("processing_error", False, False))
        self.assertTrue(stage["reference_differences"] and stage["input_differences"])
        self.assertEqual(traced["stages"]["planning"]["status"], "recovered")

    def test_planning_is_judged_by_execution_and_a_not_by_the_reference_t(self):
        form, answer, plan = reference(PEPPERONI)
        moved = deepcopy(plan)
        for action in moved:
            if action["tool"] == "place_toppings":
                action["args"]["points"] = [[x * 0.9, y * 0.9] for x, y in action["args"]["points"]]
        self.assertNotEqual(moved, plan)
        self.assertEqual(self.trace(PEPPERONI, form, answer, moved)["stages"]["planning"]["status"], "passed")

        broken = [*plan[:4], {"tool": "place_toppings", "args": {"pizza": 9, "kind": "pepperoni", "points": [[0, 0]]}}]
        stage = self.trace(PEPPERONI, form, answer, broken)["stages"]["planning"]
        self.assertEqual((stage["status"], stage["executable"], stage["replay_failure"]["step"]), ("not_executable", False, 5))
        unsent = self.trace(PEPPERONI, form, answer, plan[:-1])["stages"]["planning"]
        self.assertEqual((unsent["status"], unsent["executable"], unsent["submitted"]), ("not_submitted", True, False))
        wrong = self.trace(PEPPERONI, form, answer, olive_instead()[2])["stages"]["planning"]
        self.assertEqual((wrong["status"], wrong["input_match"]), ("processing_error", False))

    def test_the_first_order_that_lacks_information_is_kept_apart(self):
        self.assertTrue(error_tracing.information_gap(WHEAT_BASIL, "initial"))
        self.assertFalse(error_tracing.information_gap(WHEAT_BASIL, "clarified"))
        form = WHEAT_BASIL["linguistics"]["initial"]
        answer = answer_from_form(form)
        plan = deepcopy(PEPPERONI["tool_calling"])
        for action in plan:
            if action["tool"] == "place_toppings":
                action["args"]["kind"] = "basil"
        traced = self.trace(WHEAT_BASIL, form, answer, plan)
        self.assertEqual((traced["stages"]["nlu"]["status"], traced["stages"]["reasoning"]["status"]),
                         ("passed", "information_gap"))
        self.assertEqual((traced["first_mismatch"], traced["first_mismatch_status"]), ("reasoning", "information_gap"))

    def test_a_stage_without_output_stops_the_trace_and_keeps_its_reason(self):
        traced = self.trace(PEPPERONI, *reference(PEPPERONI), stopped_at="nlu")
        self.assertEqual([traced["stages"][name]["status"] for name in error_tracing.STAGES],
                         ["format_error", "not_reached", "not_reached"])
        self.assertEqual(traced["stages"]["nlu"]["stop_reason"], "max_tokens")
        self.assertEqual(traced["first_mismatch"], "nlu")

    def test_a_stored_final_score_that_disagrees_with_the_replay_is_flagged(self):
        stored = record(PEPPERONI, *olive_instead())
        stored["score"] = {"passed": True, "status": "passed", "errors": []}
        traced = error_tracing.trace_case(PEPPERONI, stored, nlu_stage="initial")
        self.assertFalse(traced["final_consistent"])
        self.assertFalse(error_tracing.summarize([traced])["final_consistent"])

    def test_inputs_are_not_changed(self):
        case, outputs = deepcopy(PEPPERONI), olive_instead()
        stored = record(case, *outputs)
        before = deepcopy((case, stored))
        error_tracing.trace_case(case, stored, nlu_stage="initial")
        self.assertEqual((case, stored), before)

    def test_summary_rates_follow_the_traced_cases(self):
        traces = [self.trace(PEPPERONI, *reference(PEPPERONI)), self.trace(PEPPERONI, *olive_instead()),
                  self.trace(PEPPERONI, *reference(PEPPERONI), stopped_at="nlu")]
        summary = error_tracing.summarize(traces)
        transition = summary["groups"]["all"]["nlu->reasoning"]
        self.assertEqual(transition["success_given_previous_success"], {"count": 1, "of": 1, "rate": 1.0})
        self.assertEqual(transition["propagation"], {"count": 1, "of": 1, "rate": 1.0})
        self.assertEqual(transition["recovery"]["count"], 0)
        self.assertEqual(summary["first_mismatch"], {"none:passed": 1, "nlu:mismatch": 1, "nlu:format_error": 1})
        self.assertEqual(summary["groups"]["all"]["final"], {"count": 1, "of": 3, "rate": 0.3333})
        self.assertTrue(summary["final_consistent"])


class TraceCommandTests(unittest.TestCase):
    def write_run(self, folder, records, *, controls=None):
        from pizzabench.batch import dataset_fingerprint
        cases = [CASES[r["case_id"]] for r in records]
        controls = controls or {"task": "Staged E2E", "input_stage": "initial", "scoring_version": "staged-e2e-v1"}
        write_json(folder / "run_manifest.json", {"provider": "anthropic", "model": "offline", "controls": controls,
                                                  "case_ids": [c["id"] for c in cases],
                                                  "dataset_fingerprint": dataset_fingerprint(cases)})
        for item in records:
            write_json(folder / f"{item['case_id']}.json", item)

    def run_command(self, *arguments):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors:
            return trace_staged_e2e.main([str(a) for a in arguments]), errors.getvalue()

    def test_the_command_writes_the_trace_and_report_outside_the_run(self):
        with TemporaryDirectory() as directory:
            run, output = Path(directory) / "run", Path(directory) / "trace"
            run.mkdir()
            self.write_run(run, [record(PEPPERONI, *reference(PEPPERONI)), record(WHEAT_BASIL, *olive_instead())])
            before = {path.name: path.read_bytes() for path in run.iterdir()}
            code, errors = self.run_command("--run", run, "--output", output)
            self.assertEqual(code, 0, errors)
            self.assertEqual({path.name: path.read_bytes() for path in run.iterdir()}, before)
            result = read_json(output / "error_trace.json")
            self.assertEqual([t["case_id"] for t in result["cases"]], ["en100_046", "en100_001"])
            self.assertEqual(result["source"]["model"], "offline")
            page = (output / "error_trace.html").read_text(encoding="utf-8")
            self.assertIn("<svg", page)
            self.assertIn("en100_001", page)

    def test_the_command_refuses_other_runs_and_writing_into_the_run(self):
        with TemporaryDirectory() as directory:
            run = Path(directory) / "run"
            run.mkdir()
            self.write_run(run, [record(PEPPERONI, *reference(PEPPERONI))])
            self.assertEqual(self.run_command("--run", run, "--output", run)[0], 2)
            manifest = read_json(run / "run_manifest.json")
            for change in ({"controls": {**manifest["controls"], "reference_stage": "t"}},
                           {"controls": {**manifest["controls"], "task": "Tool Use"}},
                           {"dataset_fingerprint": "other"}):
                with self.subTest(change=json.dumps(change)[:40]):
                    write_json(run / "run_manifest.json", {**manifest, **change})
                    code, errors = self.run_command("--run", run, "--output", Path(directory) / "trace")
                    self.assertEqual(code, 2)
                    self.assertTrue(errors)
            self.assertFalse((Path(directory) / "trace").exists())


if __name__ == "__main__":
    unittest.main()
