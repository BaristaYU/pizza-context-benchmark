from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pizzabench import ai_runner, game_cli
from pizzabench.ai_runner import reference_plan_for
from pizzabench.batch_engine import run_batch
from pizzabench.batch_report import render_html
from pizzabench.comparison import compare_summaries, render_comparison
from pizzabench.controls import build_controls
from pizzabench.data_io import read_json, read_jsonl, write_jsonl
from pizzabench.dataset_record import check_official, run_record
from pizzabench.english100 import draft_forms, rebuild
from pizzabench.environment import ToolError
from pizzabench.failure_report import load_run
from pizzabench.game import GameSession
from pizzabench.game_cli import ToolEnvironment
from pizzabench.game_orders import PRACTICE, load_orders
from pizzabench.providers import ProviderError
from scripts import run_benchmark


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/english100/benchmark_cases.jsonl"
LEGACY = ROOT / "legacy/data/samples/benchmark_cases_fixed_recipes.jsonl"
IDS = ("en100_001", "en100_002")
PRIVATE = ("REVIEW_NOTE_MARKER", "reviewer-marker", "linguistics_status", "answer_status", "approved")


def approved_rows():
    rows = deepcopy(read_jsonl(DATA)[:len(IDS)])
    for row in rows:
        row["review"].update(status="approved", linguistics_status="approved", answer_status="approved",
                             reviewer="reviewer-marker", notes="REVIEW_NOTE_MARKER")
    return rows


def draft_dataset(folder):
    rows = deepcopy(read_jsonl(DATA)[:len(IDS)])
    for row in rows:
        row["linguistics"] = draft_forms(row["source"]["wiki_key"])
        row["review"].update(status="draft", linguistics_status="draft", answer_status="draft")
    folder = Path(folder) / "draft"
    rebuild(folder, authored=rows)
    return folder / "benchmark_cases.jsonl"


def approved_dataset(folder):
    folder = Path(folder) / "approved"
    rebuild(folder, authored=approved_rows())
    return folder / "benchmark_cases.jsonl"


def orders(path):
    return [order for order in load_orders(path) if order["id"] in IDS]


class PlanPlayer:
    def __init__(self, cases, prompts, fail=None):
        self.cases, self.prompts, self.fail = cases, prompts, fail
        self.settings = {"provider": "Anthropic", "api": "anthropic-api"}
        self.provider, self.model, self.queue = "anthropic", "claude-haiku-5-5", None

    def ask(self, prompt, tools):
        self.prompts.append(prompt + json.dumps(tools))
        if self.fail:
            raise ProviderError(self.fail, "rejected")
        if self.queue is None:
            for case in self.cases:
                if json.dumps(case["question"]["order_text"], ensure_ascii=False)[1:-1] in prompt:
                    self.queue = case.get("tool_calling") or reference_plan_for(
                        case, ToolEnvironment(case).session.kitchen.snapshot())
                    break
            else:
                first = json.loads(prompt)["plan"]
                self.queue = next(case["tool_calling"] for case in self.cases if case["tool_calling"] == first)
            self.queue = [*self.queue, {"tool": "finish", "args": {}}]
        actions, self.queue = self.queue, []
        return actions, {"input": 10, "output": 10, "total": 20}

    def reply(self, results, idle=None):
        pass

    def close(self):
        pass


def play(cases, folder, prompts=None, fail=None, **options):
    prompts = [] if prompts is None else prompts
    return run_batch(cases, "anthropic", "claude-haiku-5-5", "mock-key", folder, request_interval=0,
                     session_factory=lambda *_, **__: PlanPlayer(cases, prompts, fail), **options)


class DatasetRecordTests(unittest.TestCase):
    def test_direct_e2e_and_tool_use_record_review_outside_the_prompt(self):
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            for task, cases in (("e2e", orders(path)), ("tool-use", read_jsonl(path))):
                with self.subTest(task):
                    self.assertTrue(all("review" in case for case in cases))
                    prompts, folder = [], Path(directory) / task
                    summary = play(cases, folder, prompts, task=task,
                                   data_record=run_record(cases, path))["summary"]
                    self.assertEqual(summary["passed"], 2)
                    manifest = read_json(folder / "run_manifest.json")
                    self.assertEqual(summary["data"], manifest["data"])
                    record = manifest["data"]
                    self.assertEqual((record["official"], record["consistency"]), (False, "not_checked"))
                    self.assertEqual(record["dataset"]["version"], "english100-v3")
                    self.assertEqual(record["selection"]["review_status"], "approved")
                    self.assertEqual(record["selection"]["both_approved"], 2)
                    self.assertEqual([item["id"] for item in record["selection"]["approvals"]], list(IDS))
                    self.assertEqual(load_run(folder)[0]["data"], record)
                    self.assertTrue(prompts)
                    for marker in PRIVATE:
                        self.assertFalse(any(marker in prompt for prompt in prompts), marker)
                    if task == "e2e":
                        self.assertIn("L/A 승인 2문항", render_html(summary))

    def test_draft_pilots_and_custom_cases_remain_usable_and_say_what_they_are(self):
        with TemporaryDirectory() as directory:
            path = draft_dataset(directory)
            draft = run_record(orders(path), path)
            summary = play(orders(path), Path(directory) / "run")["summary"]
        self.assertEqual(draft["dataset"]["version"], "english100-v3-draft")
        self.assertEqual((draft["selection"]["review_status"], draft["selection"]["both_approved"]), ("draft", 0))
        partial = approved_rows()
        partial[1]["review"].update(status="draft", answer_status="draft")
        self.assertEqual(run_record(partial)["selection"]["review_status"], "partial")
        unknown = run_record([{"id": "custom"}])
        self.assertEqual(unknown["dataset"], {"file": None, "sha256": None, "version": None, "review_status": None})
        self.assertEqual(unknown["selection"]["review_status"], "unknown")
        self.assertEqual((summary["passed"], summary["data"]["selection"]["review_status"]), (2, "draft"))

    def test_a_record_for_other_cases_and_an_unofficial_baseline_are_refused(self):
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            cases = read_jsonl(path)
            with self.assertRaisesRegex(ValueError, "데이터 기록"):
                play(cases, Path(directory) / "other", data_record=run_record(cases[:1], path))
            baseline = {"stage": "a", "manifest": {"data": {"official": False}}}
            with self.assertRaisesRegex(ValueError, "공식 기준 실행"):
                play(cases, Path(directory) / "substituted", task="staged-e2e", substitution=baseline,
                     data_record=run_record(cases, path, official=True))
            self.assertEqual(sorted(item.name for item in Path(directory).iterdir()), ["approved"])

    def test_resume_keeps_the_official_setting_and_dataset_version(self):
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            cases = orders(path)
            official, pilot = Path(directory) / "official", Path(directory) / "pilot"
            play(cases, official, fail=500, data_record=run_record(cases, path, official=True))
            play(cases, pilot, fail=500, data_record=run_record(cases, path))
            with self.assertRaisesRegex(ValueError, "공식 실행 여부"):
                play(cases, official, resume=True, data_record=run_record(cases, path))
            with self.assertRaisesRegex(ValueError, "공식 실행 여부"):
                play(cases, pilot, resume=True, data_record=run_record(cases, path, official=True))
            other = run_record(cases, path, official=True)
            other["dataset"]["version"] = "another"
            with self.assertRaisesRegex(ValueError, "데이터 버전"):
                play(cases, official, resume=True, data_record=other)
            result = play(cases, official, resume=True, data_record=run_record(cases, path, official=True))
            self.assertEqual((result["summary"]["passed"], result["summary"]["data"]["official"]), (2, True))
            unofficial = play(cases, pilot, resume=True, data_record=run_record(cases, path))["summary"]

            comparison = compare_summaries([result["summary"], unofficial])
            self.assertTrue(comparison["comparable"])
            self.assertTrue(any("공식이 아닌 실행" in warning for warning in comparison["warnings"]))
            self.assertEqual([run["official"] for run in comparison["runs"]], [True, False])
            self.assertEqual(comparison["runs"][0]["selection_review"]["both_approved"], 2)
            self.assertNotIn("approvals", comparison["runs"][0]["selection_review"])
            self.assertIn("공식 · english100-v3 · L/A 승인 2/2", render_comparison(comparison))

            earlier = {key: value for key, value in unofficial.items() if key != "data"}
            earlier["run_manifest"] = {key: value for key, value in earlier["run_manifest"].items() if key != "data"}
            comparison = compare_summaries([earlier, earlier])
            self.assertTrue(comparison["comparable"])
            self.assertEqual([run["official"] for run in comparison["runs"]], [None, None])
            self.assertIn("데이터 검수 기록 없음", render_comparison(comparison))
            self.assertIn("데이터 검수 기록 없음", render_html(earlier))


class OfficialGateTests(unittest.TestCase):
    def official_cli(self, *arguments):
        with patch.object(run_benchmark, "load_api_keys") as keys, \
                patch("pizzabench.providers.request_json") as request, \
                redirect_stderr(StringIO()) as errors, redirect_stdout(StringIO()) as printed:
            code = run_benchmark.main(["--official", *map(str, arguments)])
        return code, errors.getvalue(), printed.getvalue(), keys.call_count + request.call_count

    def test_draft_data_stops_before_keys_requests_or_result_folders(self):
        with TemporaryDirectory() as directory:
            path = draft_dataset(directory)
            output = Path(directory) / "run"
            for task in ("e2e", "nlu", "tool-use", "staged-e2e", "planning", "reasoning"):
                with self.subTest(task):
                    code, errors, _, calls = self.official_cli("--task", task, "--data", path, "--cases", IDS[0],
                                                               "--output-dir", output)
                    self.assertEqual((code, calls), (2, 0))
                    self.assertIn("승인", errors)
                    self.assertFalse(output.exists())
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            run_benchmark.main(["--official", "--include-practice"])

    def test_only_approved_and_regenerated_official_input_passes(self):
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            for task in ("nlu", "reasoning", "planning", "staged-e2e"):
                with self.subTest(task):
                    code, errors, printed, calls = self.official_cli(
                        "--task", task, "--data", path, "--estimate-cost", "--provider", "anthropic")
                    self.assertEqual((code, calls), (0, 0), errors)
                    self.assertEqual(json.loads(printed)["cases"], 2)
            check_official(orders(path), path)
            with self.assertRaisesRegex(ValueError, "공식 데이터 파일의 문항"):
                check_official([deepcopy(PRACTICE[0])], path)
            edited = deepcopy(orders(path))
            edited[0]["answer"]["pizzas"][0]["cuts"] = 8
            with self.assertRaisesRegex(ValueError, "공식 데이터 파일의 문항"):
                check_official(edited, path)

    def test_stale_partial_and_contradictory_data_are_rejected(self):
        def rewrite(folder, change):
            rows = read_jsonl(folder / "benchmark_cases.jsonl")
            change(rows)
            write_jsonl(folder / "benchmark_cases.jsonl", rows)

        def stale_manifest(folder):
            value = read_json(folder / "manifest.json")
            value["approved_count"] = 99
            (folder / "manifest.json").write_text(json.dumps(value), encoding="utf-8")

        def stale_input(folder):
            records = read_jsonl(folder / "inputs/planning.jsonl")
            records[0]["model_input"]["answer"]["pizzas"][0]["cuts"] = 8
            write_jsonl(folder / "inputs/planning.jsonl", records)

        changes = {
            "only L approved": (lambda folder: rewrite(folder, lambda rows: rows[0]["review"].update(
                status="draft", answer_status="draft")), "미승인"),
            "overall approval over draft fields": (lambda folder: rewrite(folder, lambda rows: rows[0][
                "review"].update(linguistics_status="draft", answer_status="draft")), "미승인"),
            "contradiction outside the selection": (lambda folder: rewrite(folder, lambda rows: rows[1][
                "review"].update(answer_status="draft")), "다시 생성할 수 없습니다"),
            "mistyped status outside the selection": (lambda folder: rewrite(folder, lambda rows: rows[1][
                "review"].update(answer_status="Approved")), "다시 생성할 수 없습니다"),
            "answer edited without rebuilding": (lambda folder: rewrite(folder, lambda rows: rows[0]["answer"][
                "pizzas"][0].update(cuts=8)), "다시 생성"),
            "stale manifest": (stale_manifest, "manifest.json"),
            "stale task input": (stale_input, "inputs/planning.jsonl"),
            "missing derived file": (lambda folder: (folder / "validation.json").unlink(), "validation.json"),
        }
        with TemporaryDirectory() as directory:
            original = approved_dataset(directory).parent
            for name, (change, message) in changes.items():
                with self.subTest(name):
                    folder = Path(directory) / "changed"
                    shutil.copytree(original, folder)
                    change(folder)
                    selected = read_jsonl(folder / "benchmark_cases.jsonl")[:1]
                    with self.assertRaisesRegex(ValueError, message):
                        run_record(selected, folder / "benchmark_cases.jsonl", official=True)
                    self.assertFalse(run_record(selected, folder / "benchmark_cases.jsonl")["official"])
                    shutil.rmtree(folder)

    def test_the_check_compares_contents_in_memory(self):
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            manifest = path.parent / "manifest.json"
            reordered = dict(reversed(list(read_json(manifest).items())))
            manifest.write_text(json.dumps(reordered), encoding="utf-8")
            before = sorted(str(item) for item in Path(directory).rglob("*"))
            blocked = AssertionError("The official check must not create temporary files")
            with patch("tempfile.mkdtemp", side_effect=blocked), patch("tempfile.mkstemp", side_effect=blocked), \
                    patch("tempfile.NamedTemporaryFile", side_effect=blocked), \
                    patch("pathlib.Path.write_text", side_effect=blocked), \
                    patch("pathlib.Path.mkdir", side_effect=blocked):
                check_official(orders(path), path)
            self.assertEqual(sorted(str(item) for item in Path(directory).rglob("*")), before)
            value = read_json(path.parent / "validation.json")
            value["cases"][0]["outcome_passed"] = 1
            (path.parent / "validation.json").write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "validation.json"):
                check_official(orders(path), path)

    def test_official_cli_run_records_scope_and_keeps_review_out_of_requests(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            path = approved_dataset(directory)
            rows = read_jsonl(path)
            answers = iter(json.dumps(row["linguistics"]["initial"]) for row in rows)
            bodies = []

            def request(_url, _headers, body, **_options):
                bodies.append(json.dumps(body, ensure_ascii=False))
                return {"choices": [{"message": {"content": next(answers)}}],
                        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}}

            output = Path(directory) / "run"
            args = ["--task", "nlu", "--provider", "vllm", "--model", "test-model", "--data", str(path),
                    "--request-interval", "0", "--official"]
            with patch.object(run_benchmark, "load_api_keys", return_value={"vllm": ""}), \
                    patch("pizzabench.providers.request_json", side_effect=request):
                self.assertEqual(run_benchmark.main([*args, "--output-dir", str(output)]), 0)
                with redirect_stderr(StringIO()) as errors:
                    self.assertEqual(run_benchmark.main([*args[:-1], "--resume", str(output)]), 2)
                self.assertIn("공식 실행 여부", errors.getvalue())
                self.assertEqual(run_benchmark.main([*args, "--resume", str(output)]), 0)
            summary = read_json(output / "summary.json")
            self.assertEqual((summary["passed"], len(bodies)), (2, 2))
            self.assertEqual((summary["data"]["official"], summary["data"]["consistency"]), (True, "regenerated"))
            self.assertEqual(summary["data"]["dataset"]["review_status"], "approved")
            for marker in PRIVATE:
                self.assertFalse(any(marker in body for body in bodies), marker)


class DirectE2EControlTests(unittest.TestCase):
    def fingerprint(self, cases, oven_seconds=6, task="e2e"):
        return build_controls(cases, {}, task=task, environment_options={"oven_seconds": oven_seconds})["fingerprint"]

    def test_model_facing_sources_are_hashed(self):
        sources = build_controls(orders(DATA), {})["source_files"]
        for name in ("game_cli", "environment", "menu", "game", "kitchen", "ai_runner", "grading"):
            self.assertIn(f"pizzabench/{name}.py", sources)

    def test_only_settings_that_reach_the_kitchen_change_the_fingerprint(self):
        practice = [deepcopy(PRACTICE[0])]
        self.assertNotEqual(self.fingerprint(practice, 6), self.fingerprint(practice, 9))
        self.assertEqual(self.fingerprint(practice, 6), build_controls(practice, {})["fingerprint"])
        stated = orders(DATA)
        self.assertEqual(self.fingerprint(stated, 6), self.fingerprint(stated, 9))

    def test_what_the_model_first_receives_is_part_of_the_condition(self):
        for task, cases in (("e2e", orders(DATA)), ("tool-use", read_jsonl(DATA)[:1])):
            with self.subTest(task):
                before = build_controls(cases, {}, task=task)
                original = ToolEnvironment.ready
                with patch.object(ToolEnvironment, "ready", lambda env: {**original(env), "hint": "changed"}):
                    after = build_controls(cases, {}, task=task)
                self.assertEqual(before["source_files"], after["source_files"])
                self.assertNotEqual(before["fingerprint"], after["fingerprint"])
        unchanged = self.fingerprint(orders(DATA))
        with patch.object(game_cli, "menu", return_value={"version": "changed"}):
            self.assertNotEqual(self.fingerprint(orders(DATA)), unchanged)

    def test_resume_refuses_a_changed_effective_setting_only(self):
        with TemporaryDirectory() as directory:
            for name, cases, accepted in (("practice", [deepcopy(PRACTICE[0])], False), ("stated", orders(DATA), True)):
                with self.subTest(name):
                    folder = Path(directory) / name
                    play(cases, folder, fail=500, environment_options={"oven_seconds": 6})
                    if accepted:
                        play(cases, folder, resume=True, fail=500, environment_options={"oven_seconds": 9})
                    else:
                        with self.assertRaisesRegex(ValueError, "통제변수"):
                            play(cases, folder, resume=True, environment_options={"oven_seconds": 9})


def invoke_cli(arguments, reply):
    sent = []

    def request(url, _headers, _body, **_options):
        sent.append(url)
        if isinstance(reply, Exception):
            raise reply
        return deepcopy(reply)

    keys = {"vllm": "", "anthropic": "mock-key", "openai": "mock-key", "gemini": "mock-key"}
    with patch.object(run_benchmark, "load_api_keys", return_value=keys), \
            patch("pizzabench.providers.request_json", side_effect=request), \
            redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors:
        code = run_benchmark.main([*map(str, arguments), "--request-interval", "0"])
    if code != 0:
        raise AssertionError(errors.getvalue())
    return len(sent)


OBSERVE = {"choices": [{"message": {"content": None, "tool_calls": [
    {"id": "call_1", "type": "function", "function": {"name": "observe", "arguments": "{}"}}]}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}


class CostlySession(PlanPlayer):
    USAGE = {"input": 1_000_000, "output": 0, "total": 1_000_000}

    def ask(self, prompt, tools):
        return [{"tool": "observe", "args": {}}], dict(self.USAGE)


class ResumePolicyTests(unittest.TestCase):
    def test_official_request_limit_is_not_attempted_again_while_a_pilot_is(self):
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            for official, resumed_requests, attempts in ((True, 0, 1), (False, 1, 2)):
                with self.subTest(official=official):
                    folder = Path(directory) / f"official_{official}"
                    arguments = ["--task", "e2e", "--provider", "vllm", "--model", "test-model", "--data", path,
                                 "--cases", IDS[0], "--max-requests", "1", *(["--official"] if official else [])]
                    self.assertEqual(invoke_cli([*arguments, "--output-dir", folder], OBSERVE), 1)
                    self.assertEqual(invoke_cli([*arguments, "--resume", folder], OBSERVE), resumed_requests)
                    record = read_json(folder / f"{IDS[0]}.json")
                    self.assertEqual((record["termination"], len(record["attempts"])), ("request_limit", attempts))
                    self.assertEqual(len(list((folder / "history" / IDS[0]).glob("attempt_*.json"))), attempts)
                    summary = read_json(folder / "summary.json")
                    self.assertEqual(summary["resume_policy"], read_json(folder / "run_manifest.json")["resume_policy"])
                    self.assertEqual(summary["resume_policy"]["case_resource_limits"],
                                     "preserve" if official else "retry")
                    self.assertEqual("request_limit" in summary["resume_policy"]["retried_terminations"],
                                     not official)

    def test_only_case_limits_are_final_in_an_official_round(self):
        def runner_for(termination, ran):
            def runner(case, session, **_):
                ran.append(case["id"])
                return {"case_id": case["id"], "model": session.model, "termination": termination, "requests": 1,
                        "usage": [], "cost": {"total_usd": 0.02}, "score": None}
            return runner

        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            cases = orders(path)
            expected = {"time_limit": [], "request_limit": [], "tool_limit": [], "cost_limit": [],
                        "tool_error_limit": [], "model_refusal": [], "finished": [],
                        "api_error": list(IDS), "cancelled": list(IDS), "environment_error": list(IDS)}
            for termination, rerun in expected.items():
                with self.subTest(termination):
                    folder = Path(directory) / termination
                    limit = {"max_cost_usd": 0.01} if termination == "cost_limit" else {}
                    play(cases, folder, agent_runner=runner_for(termination, []), **limit,
                         data_record=run_record(cases, path, official=True))
                    ran = []
                    play(cases, folder, resume=True, agent_runner=runner_for("finished", ran), **limit,
                         data_record=run_record(cases, path, official=True))
                    self.assertEqual(ran, rerun)
                    for case_id in IDS:
                        attempts = read_json(folder / f"{case_id}.json")["attempts"]
                        first_ran = not (termination == "environment_error" and case_id == IDS[1])
                        self.assertEqual(len(attempts), int(first_ran) + (case_id in rerun))

    def test_a_case_cut_by_the_batch_budget_is_not_a_case_limit_result(self):
        unit = ai_runner.cost_of([CostlySession.USAGE], "anthropic", "claude-haiku-5-5")["total_usd"]
        scenarios = {
            "only the batch budget": (None, 1.5, 20, ["batch", None], list(IDS)),
            "second case receives the remainder": (1.5, 2.5, 2.5, ["case", "batch"], [IDS[1]]),
            "own limit with the batch also spent": (1.5, 1.5, 1.5, ["case", None], [IDS[1]]),
            "own limit without a batch budget": (1.5, None, None, ["case", "case"], []),
        }
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            cases = orders(path)
            for name, (per_case, total, resumed_total, scopes, rerun) in scenarios.items():
                with self.subTest(name):
                    folder = Path(directory) / name.replace(" ", "_")
                    sent = []

                    class Session(CostlySession):
                        def ask(self, prompt, tools):
                            sent.append(prompt)
                            return super().ask(prompt, tools)

                    def run(budget, resume=False):
                        return run_batch(
                            cases, "anthropic", "claude-haiku-5-5", "mock-key", folder, resume=resume,
                            request_interval=0, max_requests=5, session_factory=lambda *_, **__: Session(cases, []),
                            max_cost_usd=None if per_case is None else per_case * unit,
                            max_total_cost_usd=None if budget is None else budget * unit,
                            data_record=run_record(cases, path, official=True))

                    first = run(total)
                    self.assertEqual([report.get("cost_limit_scope") for report in first["reports"]], scopes)
                    before = {case_id: len(read_json(folder / f"{case_id}.json").get("attempts", []))
                              for case_id in IDS}
                    sent.clear()
                    run(resumed_total, resume=True)
                    grew = [case_id for case_id in IDS
                            if len(read_json(folder / f"{case_id}.json").get("attempts", [])) > before[case_id]]
                    self.assertEqual(grew, rerun)
                    self.assertEqual(bool(sent), bool(rerun))


REFUSAL = {"content": [{"type": "text", "text": "partial answer"},
                       {"type": "tool_use", "id": "toolu_1", "name": "create", "input": {"dough": "regular"}}],
           "stop_reason": "refusal", "usage": {"input_tokens": 120, "output_tokens": 6},
           "stop_details": {"type": "refusal", "category": "cyber", "explanation": "Declined.",
                            "fallback_credit_token": "opaque-credit"}}


class RefusalRunTests(unittest.TestCase):
    def test_a_refusal_is_a_kept_model_result_on_every_task_path(self):
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            variants = [(task, False) for task in ("nlu", "reasoning", "planning", "staged-e2e", "e2e", "tool-use")]
            for task, official in [*variants, ("nlu", True), ("e2e", True)]:
                with self.subTest(task=task, official=official):
                    folder = Path(directory) / f"{task}_{official}"
                    arguments = ["--task", task, "--provider", "anthropic", "--model", "claude-haiku-5-5",
                                 "--data", path, "--cases", IDS[0], *(["--official"] if official else [])]
                    self.assertEqual(invoke_cli([*arguments, "--output-dir", folder], REFUSAL), 1)
                    self.assertEqual(invoke_cli([*arguments, "--resume", folder], REFUSAL), 0)
                    record = read_json(folder / f"{IDS[0]}.json")
                    self.assertEqual((record["termination"], record["error"], len(record["attempts"])),
                                     ("model_refusal", None, 1))
                    self.assertIsNone(record["score"])
                    self.assertEqual([(item["input"], item["output"]) for item in record["usage"]], [(120, 6)])
                    self.assertGreater(record["cost"]["total_usd"], 0)
                    if task == "staged-e2e":
                        self.assertEqual((record["failed_stage"], list(record["stages"])), ("nlu", ["nlu"]))
                        reply = record["stages"]["nlu"]
                    else:
                        reply = record["turns"][0] if task in {"e2e", "tool-use"} else record
                    self.assertEqual((reply["stop_reason"], reply["stop_details"]["category"]), ("refusal", "cyber"))
                    self.assertEqual(reply["raw_reply"][0]["text"], "partial answer")
                    self.assertNotIn("normalized_answer", reply)
                    if task in {"e2e", "tool-use"}:
                        self.assertEqual((record["tool_calling"], record["execution"]["trace"]), ([], []))
                    else:
                        self.assertNotIn("execution", record)

                    summary = read_json(folder / "summary.json")
                    self.assertEqual((summary["attempted"], summary["completed"], summary["passed"],
                                      summary["model_refusals"], summary["api_errors"]), (1, 0, 0, 1, 0))
                    self.assertEqual(summary["cumulative_tokens"]["total"], 126)
                    row = summary["rows"][0]
                    self.assertEqual([item["category"] for item in row["diagnostics"]], ["model_refusal"])
                    entry = load_run(folder)[1][IDS[0]]
                    self.assertEqual((entry["status"], entry["passed"]), ("model_refusal", False))
                    self.assertEqual(entry["response_stop_reasons"].get("refusal"), 1)
                    comparison = compare_summaries([summary])
                    self.assertEqual((comparison["runs"][0]["model_refusals"], comparison["runs"][0]["api_errors"]),
                                     (1, 0))
                    self.assertIn("모델 거절 1", render_comparison(comparison))
                    self.assertIn("모델 거절 1개", render_html(summary))
                    for saved in folder.rglob("*.json"):
                        self.assertNotIn("opaque-credit", saved.read_text(encoding="utf-8"))

    def test_gemini_and_openai_refusals_end_both_runners_the_same_way(self):
        replies = {
            ("gemini", "gemini-3.1-flash-lite"): {
                "promptFeedback": {"blockReason": "SAFETY"},
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 6, "totalTokenCount": 126}},
            ("openai", "gpt-5.4-nano"): {
                "status": "completed", "usage": {"input_tokens": 120, "output_tokens": 6, "total_tokens": 126},
                "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "No."}]}]},
        }
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            for (provider, model), reply in replies.items():
                for task in ("nlu", "staged-e2e", "e2e"):
                    with self.subTest(provider=provider, task=task):
                        folder = Path(directory) / f"{provider}_{task}"
                        arguments = ["--task", task, "--provider", provider, "--model", model, "--data", path,
                                     "--cases", IDS[0], "--official"]
                        self.assertEqual(invoke_cli([*arguments, "--output-dir", folder], reply), 1)
                        self.assertEqual(invoke_cli([*arguments, "--resume", folder], reply), 0)
                        record = read_json(folder / f"{IDS[0]}.json")
                        self.assertEqual((record["termination"], record["error"], record["score"]),
                                         ("model_refusal", None, None))
                        self.assertEqual(len(record["attempts"]), 1)
                        summary = read_json(folder / "summary.json")
                        self.assertEqual((summary["model_refusals"], summary["api_errors"],
                                          summary["cumulative_tokens"]["total"]), (1, 0, 126))

    def test_transport_errors_stay_recoverable_api_errors(self):
        with TemporaryDirectory() as directory:
            path = approved_dataset(directory)
            for task in ("nlu", "e2e"):
                with self.subTest(task):
                    folder = Path(directory) / task
                    arguments = ["--task", task, "--provider", "anthropic", "--model", "claude-haiku-5-5",
                                 "--data", path, "--cases", IDS[0], "--official"]
                    failure = ProviderError(529, "overloaded")
                    self.assertEqual(invoke_cli([*arguments, "--output-dir", folder], failure), 1)
                    self.assertEqual(invoke_cli([*arguments, "--resume", folder], failure), 1)
                    summary = read_json(folder / "summary.json")
                    self.assertEqual((summary["api_errors"], summary["model_refusals"]), (1, 0))

    def test_summaries_written_before_refusals_were_counted_still_load(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory) / "run"
            summary = play(orders(DATA), folder, fail=500)["summary"]
            del summary["model_refusals"], summary["resume_policy"]
            (folder / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
            self.assertIn("모델 거절 0개", render_html(summary))
            comparison = compare_summaries([summary])
            self.assertEqual((comparison["runs"][0]["api_errors"], comparison["runs"][0]["model_refusals"]), (2, 0))
            self.assertEqual({entry["status"] for entry in load_run(folder)[1].values()}, {"api_error"})


class CaseSelectionTests(unittest.TestCase):
    def selected(self, *arguments):
        with redirect_stdout(StringIO()) as printed, redirect_stderr(StringIO()) as errors:
            code = run_benchmark.main(["--task", "nlu", "--provider", "anthropic", "--estimate-cost", *arguments])
        return [row["case_id"] for row in json.loads(printed.getvalue())["rows"]] if code == 0 else errors.getvalue()

    def test_named_cases_are_cut_only_by_an_explicit_limit(self):
        wanted = [f"en100_{number:03d}" for number in range(41, 66)]
        self.assertEqual(self.selected("--cases", ",".join(wanted)), wanted)
        self.assertEqual(self.selected("--cases", ",".join(wanted), "--max-cases", "3"), wanted[:3])
        self.assertEqual(self.selected(), [f"en100_{number:03d}" for number in range(1, 11)])
        self.assertEqual(len(self.selected("--max-cases", "100")), 100)
        self.assertIn("Repeated case", self.selected("--cases", "en100_001,en100_001"))
        self.assertIn("at least one", self.selected("--cases", ","))

    def test_the_run_sends_every_case_the_estimate_counts(self):
        wanted = [f"en100_{number:03d}" for number in range(1, 13)]
        bodies = []

        def request(_url, _headers, body, **_options):
            bodies.append(body)
            return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            output = Path(directory) / "run"
            with patch.object(run_benchmark, "load_api_keys", return_value={"vllm": ""}), \
                    patch("pizzabench.providers.request_json", side_effect=request):
                self.assertEqual(run_benchmark.main([
                    "--task", "nlu", "--provider", "vllm", "--model", "test-model", "--cases", ",".join(wanted),
                    "--request-interval", "0", "--output-dir", str(output)]), 0)
            self.assertEqual(read_json(output / "run_manifest.json")["case_ids"], wanted)
        self.assertEqual(len(bodies), len(wanted))


class IncompatibleStateTests(unittest.TestCase):
    def test_incompatible_explicit_states_are_never_replaced_by_a_new_kitchen(self):
        legacy = read_jsonl(LEGACY)[0]
        current = orders(DATA)[0]
        variants = {
            "0.2 sample": legacy,
            "0.2 state without a declared version": {k: v for k, v in legacy.items() if k != "environment_version"},
            "0.2 declared without a state": {k: v for k, v in legacy.items() if k != "state"},
            "older kitchen": {**current, "state": {**current["state"], "environment_version": "mock-kitchen-3"}},
            "empty state": {**current, "state": {}},
            "state that is not an object": {**current, "state": []},
        }
        for name, row in variants.items():
            with self.subTest(name):
                with self.assertRaises(ToolError):
                    GameSession(row)
                with TemporaryDirectory() as directory:
                    path = Path(directory) / "cases.jsonl"
                    write_jsonl(path, [row])
                    with self.assertRaises(ValueError):
                        load_orders(path)

    def test_orders_without_a_state_keep_the_default_kitchen(self):
        for order in (*PRACTICE, {**deepcopy(PRACTICE[0]), "state": None}):
            self.assertEqual(GameSession(order, oven_seconds=9).kitchen.oven_seconds, 9)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            write_jsonl(path, [{**PRACTICE[0], "id": "custom_without_state"}])
            self.assertNotIn("state", load_orders(path)[-1])

    def test_every_command_line_path_stops_before_a_model_request(self):
        with TemporaryDirectory() as directory, patch("pizzabench.providers.request_json") as request, \
                patch.object(run_benchmark, "load_api_keys", return_value={"anthropic": "mock-key"}):
            case_id = read_jsonl(LEGACY)[0]["id"]
            for task in ("e2e", "tool-use", "planning", "staged-e2e", "computer-use"):
                with self.subTest(task), redirect_stderr(StringIO()) as errors, redirect_stdout(StringIO()):
                    output = Path(directory) / task
                    code = run_benchmark.main(["--task", task, "--provider", "anthropic", "--data", str(LEGACY),
                                               "--cases", case_id, "--output-dir", str(output)])
                    self.assertEqual(code, 2, errors.getvalue())
                    self.assertFalse(output.exists())
            with redirect_stderr(StringIO()) as errors:
                self.assertEqual(game_cli.main(["--data", str(LEGACY), "--case", case_id]), 2)
            self.assertIn("0.2", errors.getvalue())
            with self.assertRaisesRegex(ValueError, "주방에서 열 수 없는"):
                play([read_jsonl(LEGACY)[0]], Path(directory) / "batch")
        request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
