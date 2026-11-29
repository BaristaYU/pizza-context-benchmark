from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from pizzabench import planning
from pizzabench.data_io import read_json, write_jsonl
from pizzabench.english100 import make_initial_state, plan_from_answer
from pizzabench.l_to_a import answer_from_form
from pizzabench.linguistics_form import from_ticks
from pizzabench.providers import ProviderError, RequestPacer
from scripts import analyze_failures, run_benchmark


def sample_case():
    first, clarified = from_ticks(": fig"), from_ticks(": olive")
    state, answer = make_initial_state(), answer_from_form(clarified)
    return {"id": "case_test", "state": state, "environment_version": state["environment_version"],
            "question": {"order_text": "An order.", "clarification_text": "With olives.",
                         "recipe_text": "PRIVATE_RECIPE"},
            "answer": answer, "linguistics": {"initial": first, "clarified": clarified},
            "source": {"recipe": "PRIVATE_RECIPE"}, "execution": "PRIVATE_EXECUTION",
            "tool_calling": plan_from_answer(answer, state)}


def provider_reply(*, text="", actions=()):
    calls = [{"id": f"call_{index}", "type": "function",
              "function": {"name": action["tool"], "arguments": json.dumps(action["args"])}}
             for index, action in enumerate(actions)]
    return {"choices": [{"message": {"content": text, "tool_calls": calls}}], "usage": {}}


class IndependentStageTests(unittest.TestCase):
    def setUp(self):
        self.case = sample_case()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.data = self.directory / "cases.jsonl"
        write_jsonl(self.data, [self.case])
        self.args = ["--provider", "vllm", "--model", "offline", "--data", str(self.data), "--request-interval", "0"]

    def run_stage(self, task, folder, provider, *options):
        with patch.object(run_benchmark, "load_api_keys", return_value={"vllm": ""}), \
                patch("pizzabench.providers.request_json", side_effect=provider), redirect_stdout(StringIO()):
            self.assertEqual(run_benchmark.main([*self.args, "--task", task, "--output-dir", str(folder), *options]), 0)
        summary = read_json(folder / "summary.json")
        return summary, read_json(folder / summary["rows"][0]["result_file"])

    def test_batch_cli_rejects_nonfinite_costs_before_loading_keys(self):
        with patch.object(run_benchmark, "load_api_keys") as keys, redirect_stderr(StringIO()) as stderr:
            for flag in ("--max-cost", "--max-total-cost"):
                for value in ("nan", "inf", "1e309"):
                    with self.subTest(flag=flag, value=value):
                        self.assertEqual(run_benchmark.main([*self.args, "--task", "nlu", flag, value]), 2)
            self.assertIn("유한한", stderr.getvalue())
            keys.assert_not_called()

    def test_repetition_metadata_is_immutable_on_resume(self):
        folder = self.directory / "repeat"
        condition = ["--repeat-index", "2", "--repeat-count", "3", "--seed", "42"]
        provider = Mock(return_value=provider_reply(text=json.dumps(self.case["linguistics"]["initial"])))
        summary, row = self.run_stage("nlu", folder, provider, *condition)
        expected = {"repeat_index": 2, "repeat_count": 3,
                    "sampling_seed": {"requested": 42, "value": 42, "status": "configured"}}
        self.assertEqual(summary["reproducibility"], expected)
        self.assertEqual(read_json(folder / "run_manifest.json")["reproducibility"], expected)
        self.assertEqual(provider.call_args.args[2]["seed"], 42)
        self.assertEqual(row["model_settings"]["sampling_seed"], expected["sampling_seed"])
        resume = [*self.args, "--task", "nlu", "--resume", str(folder)]
        with patch.object(run_benchmark, "load_api_keys", return_value={"vllm": ""}), \
                patch("pizzabench.providers.request_json") as request, \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()) as stderr:
            self.assertEqual(run_benchmark.main([*resume, *condition]), 0)
            wrong_round = ["--repeat-index", "1", "--repeat-count", "3", "--seed", "42"]
            self.assertEqual(run_benchmark.main([*resume, *wrong_round]), 2)
            self.assertIn("실험 회차", stderr.getvalue())
            request.assert_not_called()

    def test_nlu_stages_reveal_their_own_utterances_and_keep_distinct_run_identity(self):
        for stage in ("initial", "clarified"):
            with self.subTest(stage=stage):
                def provider(_url, _headers, body, **_):
                    self.assertNotIn("tools", body)
                    prompt = body["messages"][0]["content"]
                    self.assertNotIn("PRIVATE_", prompt)
                    self.assertIn('exactly one top-level key, "pizzas"', prompt)
                    self.assertIn('"pizzas" is a nonempty JSON array', prompt)
                    self.assertIn('and a "sides" array', prompt)
                    inputs = json.loads(prompt.rsplit("\n\n", 1)[-1])
                    question = {"order_text": self.case["question"]["order_text"]}
                    if stage == "clarified":
                        question["clarification_text"] = self.case["question"]["clarification_text"]
                    self.assertEqual(inputs, {"question": question})
                    return provider_reply(text=json.dumps(self.case["linguistics"][stage]))

                summary, row = self.run_stage("nlu", self.directory / stage, provider, "--nlu-stage", stage)
                self.assertEqual((summary["input_stage"], summary["passed"]), (stage, 1))
                self.assertEqual(row["normalized_answer"], self.case["linguistics"][stage])
        with patch.object(run_benchmark, "load_api_keys", return_value={"vllm": ""}), \
                patch("pizzabench.providers.request_json") as request, redirect_stderr(StringIO()):
            self.assertEqual(run_benchmark.main([*self.args, "--task", "nlu", "--nlu-stage", "clarified",
                                                 "--resume", str(self.directory / "initial")]), 2)
            request.assert_not_called()

    def test_planning_accepts_different_valid_sequences_and_records_incomplete_replay(self):
        alternative = [action for action in self.case["tool_calling"] if action["tool"] != "cut"]

        def provider(_url, _headers, body, **_):
            self.assertNotIn("tools", body)
            prompt = body["messages"][0]["content"]
            self.assertNotIn("PRIVATE_", prompt)
            inputs = json.loads(prompt.rsplit("\n\n", 1)[-1])
            self.assertEqual(set(inputs), {"state", "answer", "tools"})
            self.assertEqual(inputs["state"], self.case["state"])
            self.assertNotIn("clarify", {spec["name"] for spec in inputs["tools"]})
            return provider_reply(text=json.dumps(alternative))

        summary, row = self.run_stage("planning", self.directory / "planning", provider)
        self.assertEqual(summary["passed"], 1)
        self.assertTrue(row["submitted"])
        self.assertEqual(row["normalized_answer"], alternative)
        before = deepcopy(self.case["state"])
        incomplete = planning.assess_response(self.case, json.dumps(alternative[:-1]))
        self.assertEqual(incomplete["score"]["status"], "not_submitted")
        broken = planning.assess_response(self.case, json.dumps([*alternative[:1], {"tool": "spread", "args": {"pizza": 99}}]))
        self.assertEqual(broken["score"]["status"], "execution_error")
        self.assertEqual(broken["replay_failure"]["step"], 2)
        self.assertEqual(len(broken["execution"]["trace"]), 2)
        self.assertEqual(self.case["state"], before)
        self.assertEqual(planning.assess_response(self.case, "{}")["score"]["status"], "format_error")

    def test_planning_cli_replays_only_within_the_recorded_limits(self):
        plan = self.case["tool_calling"]
        provider = Mock(return_value=provider_reply(text=json.dumps(plan)))
        limited, report = self.run_stage("planning", self.directory / "limited", provider, "--max-tools", "1")
        self.assertEqual(report["termination"], "tool_limit")
        self.assertEqual(report["score"]["status"], "tool_limit")
        self.assertFalse(report["submitted"])
        self.assertEqual(len(report["execution"]["trace"]), 1)
        self.assertEqual(report["limits"]["tools"], 1)
        self.assertEqual(limited["controls"]["limits"]["tools"], 1)

        complete, report = self.run_stage("planning", self.directory / "complete", provider,
                                          "--max-tools", str(len(plan)))
        self.assertEqual(report["termination"], "finished")
        self.assertTrue(report["score"]["passed"])
        self.assertNotEqual(limited["control_fingerprint"], complete["control_fingerprint"])

        with patch.object(planning, "monotonic", side_effect=[0, 0, 2]):
            _, timed = self.run_stage("planning", self.directory / "timed", provider, "--max-seconds", "1")
        self.assertEqual(timed["termination"], "time_limit")
        self.assertEqual(timed["execution"]["trace"], [])
        self.assertEqual(timed["limits"]["seconds"], 1)

        provider.reset_mock()
        with patch.object(RequestPacer, "delay", return_value=2):
            _, before_request = self.run_stage("planning", self.directory / "delayed", provider,
                                               "--max-seconds", "1")
        self.assertEqual(before_request["termination"], "time_limit")
        self.assertEqual(before_request["requests"], 0)
        provider.assert_not_called()

    def test_staged_e2e_uses_generated_inputs_and_grades_the_final_pizza(self):
        form = from_ticks(": fig")
        answer = answer_from_form(form)
        for stage, served_answer in [("initial", self.case["answer"]), ("clarified", answer)]:
            with self.subTest(stage=stage):
                write_jsonl(self.data, [{key: value for key, value in self.case.items()
                                        if key not in {"linguistics", "tool_calling"}}])
                plan = plan_from_answer(served_answer, self.case["state"])
                prompts = []

                def provider(_url, _headers, body, **_):
                    self.assertNotIn("tools", body)
                    self.assertEqual(len(body["messages"]), 1)
                    prompt = body["messages"][0]["content"]
                    self.assertNotIn("PRIVATE_", prompt)
                    output = (form, answer, plan)[len(prompts)]
                    prompts.append(json.loads(prompt.rsplit("\n\n", 1)[-1]))
                    return provider_reply(text=json.dumps(output))

                summary, row = self.run_stage("staged-e2e", self.directory / stage, provider, "--nlu-stage", stage)
                question = {"order_text": "An order."}
                if stage == "clarified":
                    question["clarification_text"] = "With olives."
                self.assertEqual(prompts[0], {"question": question})
                self.assertEqual(set(prompts[1]), {"linguistics", "menu"})
                self.assertEqual(prompts[1]["linguistics"], form)
                self.assertEqual(set(prompts[2]), {"answer", "state", "tools"})
                self.assertEqual(prompts[2]["answer"], answer)
                self.assertEqual(prompts[2]["state"], self.case["state"])
                expected = stage == "initial"
                self.assertEqual((summary["input_stage"], summary["requests"], summary["passed"]), (stage, 3, int(expected)))
                self.assertEqual([item["normalized_answer"] for item in row["stages"].values()], [form, answer, plan])
                self.assertEqual(row["score"]["passed"], expected)
                self.assertTrue(row["submitted"])
                self.assertEqual(summary["rows"][0]["tool_calls"], len(plan))
                self.assertEqual(row["execution"]["trace"][-1]["tool"], "serve")

    def test_staged_e2e_records_the_stage_that_stopped_progress(self):
        form, answer = self.case["linguistics"]["clarified"], self.case["answer"]
        stage_values = [json.dumps(value) for value in (form, answer, self.case["tool_calling"])]
        cut_index = next(i for i, step in enumerate(self.case["tool_calling"]) if step["tool"] == "cut")
        invalid_plan = [*self.case["tool_calling"][:cut_index], {"tool": "cut", "args": {"pizza": 1, "angle": 10**400}}]
        failures = [
            ("bad_answer", [stage_values[0], '{"pizzas": ['], "finished", "reasoning", "format_error"),
            ("bad_action", [*stage_values[:2], json.dumps(invalid_plan)], "finished", "execution", "execution_error"),
        ]
        for label, outputs, termination, failed_stage, status in failures:
            with self.subTest(status=status):
                replies = iter(outputs)

                def provider(_url, _headers, _body, **_):
                    return provider_reply(text=next(replies))

                folder = self.directory / label
                summary, row = self.run_stage("staged-e2e", folder, provider)
                self.assertEqual((row["termination"], row["requests"], row["failed_stage"]),
                                 (termination, len(outputs), failed_stage))
                self.assertEqual(summary["stage_failures"], {failed_stage: 1})
                self.assertEqual(row["score"]["status"], status)
                self.assertEqual(row["stages"]["nlu"]["normalized_answer"], form)
                if status == "execution_error":
                    self.assertEqual(row["replay_failure"]["step"], cut_index + 1)
                    self.assertFalse(row["execution"]["trace"][-1]["ok"])
                else:
                    self.assertEqual(row["stages"]["reasoning"]["response_text"], outputs[1])
                    self.assertNotIn("planning", row["stages"])
                analysis = analyze_failures.build_report([folder])
                self.assertEqual(analysis["runs"][0]["task"], "Staged E2E")
                self.assertEqual(analysis["cases"][0]["results"][0]["failed_stage"], failed_stage)

    def test_staged_e2e_respects_request_tool_and_time_limits(self):
        outputs = [json.dumps(value) for value in (self.case["linguistics"]["clarified"],
                                                  self.case["answer"], self.case["tool_calling"])]
        limits = [
            ("request_limit", "planning", 2, ("--max-requests", "2")),
            ("tool_limit", "execution", 3, ("--max-tools", "1")),
            ("time_limit", "reasoning", 1, ("--max-seconds", "10", "--request-interval", "20")),
        ]
        for termination, failed_stage, requests, args in limits:
            with self.subTest(termination=termination):
                replies = iter(outputs[:requests])
                summary, row = self.run_stage("staged-e2e", self.directory / termination,
                                              lambda *_args, **_kwargs: provider_reply(text=next(replies)), *args)
                self.assertEqual((row["termination"], row["failed_stage"], row["requests"]),
                                 (termination, failed_stage, requests))
                self.assertEqual(summary["passed"], 0)
                if termination == "tool_limit":
                    self.assertEqual(len(row["execution"]["trace"]), 1)

    def test_staged_e2e_saves_partial_request_usage_on_quota_failure(self):
        response = provider_reply(text=json.dumps(self.case["linguistics"]["clarified"]))
        response["usage"] = {"prompt_tokens": 30, "completion_tokens": 12, "total_tokens": 42}
        folder = self.directory / "quota"
        request = Mock(side_effect=[response, ProviderError(429, "quota")])
        summary, row = self.run_stage("staged-e2e", folder, request)
        self.assertEqual(request.call_count, 2)
        self.assertEqual((summary["batch_stop_reason"], row["failed_stage"]), ("quota", "reasoning"))
        self.assertEqual(row["cost"]["total"], 42)
        self.assertEqual(row["stages"]["nlu"]["response_text"], response["choices"][0]["message"]["content"])

    def test_reference_substitution_reuses_the_earlier_stages_and_compares_the_pair(self):
        wrong_form, correct_form = (self.case["linguistics"][stage] for stage in ("initial", "clarified"))
        wrong_answer, correct_answer = answer_from_form(wrong_form), self.case["answer"]
        wrong_plan = plan_from_answer(wrong_answer, self.case["state"])
        correct_plan = self.case["tool_calling"]
        baseline = self.directory / "baseline"
        condition = ["--nlu-stage", "clarified"]
        original = Mock(side_effect=[provider_reply(text=json.dumps(value)) for value in (wrong_form, wrong_answer, wrong_plan)])
        summary, original_row = self.run_stage("staged-e2e", baseline, original, *condition,
                                               "--repeat-index", "2", "--repeat-count", "3", "--seed", "42")
        self.assertEqual(summary["passed"], 0)
        reproducibility = summary["reproducibility"]
        self.assertEqual([call.args[2]["seed"] for call in original.call_args_list], [42, 42, 42])

        for stage, expected_requests, sources in [("l", 2, ["reference", "model", "model"]),
                                                   ("a", 1, ["baseline", "reference", "model"]),
                                                   ("t", 0, ["baseline", "baseline", "reference"])]:
            with self.subTest(stage=stage):
                output = self.directory / stage
                replacement = [*condition, "--baseline", str(baseline), "--replace-stage", stage]
                prompts = []

                def provider(_url, _headers, body, **_):
                    self.assertNotIn("tools", body)
                    self.assertEqual(body["seed"], 42)
                    self.assertEqual(len(body["messages"]), 1)
                    prompt = body["messages"][0]["content"]
                    self.assertNotIn("PRIVATE_", prompt)
                    inputs = json.loads(prompt.rsplit("\n\n", 1)[-1])
                    prompts.append(inputs)
                    if stage == "l" and len(prompts) == 1:
                        self.assertEqual(set(inputs), {"linguistics", "menu"})
                        self.assertEqual(inputs["linguistics"], correct_form)
                        return provider_reply(text=json.dumps(correct_answer))
                    self.assertEqual(set(inputs), {"answer", "state", "tools"})
                    self.assertEqual(inputs["answer"], correct_answer)
                    return provider_reply(text=json.dumps(correct_plan))

                if stage == "t":
                    with patch.object(run_benchmark, "load_api_keys") as keys, \
                            patch("pizzabench.providers.request_json") as request, redirect_stdout(StringIO()):
                        args = [*self.args, "--task", "staged-e2e", *replacement, "--output-dir", str(output)]
                        self.assertEqual(run_benchmark.main(args), 0)
                        keys.assert_not_called()
                        request.assert_not_called()
                    summary, row = read_json(output / "summary.json"), read_json(output / "case_test.json")
                else:
                    summary, row = self.run_stage("staged-e2e", output, provider, *replacement)
                self.assertEqual((summary["passed"], summary["requests"], len(prompts)), (1, expected_requests, expected_requests))
                self.assertEqual(summary["reproducibility"], reproducibility)
                self.assertEqual([entry["source"] for entry in row["stages"].values()], sources)
                if stage in {"a", "t"}:
                    self.assertEqual(row["stages"]["nlu"]["normalized_answer"], wrong_form)
                if stage == "t":
                    self.assertEqual(row["stages"]["reasoning"]["normalized_answer"], wrong_answer)
                comparison = read_json(output / "substitution_comparison.json")
                self.assertEqual((comparison["paired"], comparison["recovered"], comparison["difference_percentage_points"]),
                                 (1, 1, 100.0))
                self.assertEqual(comparison["rows"][0]["transition"], "recovered")
                analysis = analyze_failures.build_report([baseline, output])
                self.assertEqual(analysis["runs"][1]["reference_stage"], stage)
        self.assertEqual(read_json(baseline / "case_test.json"), original_row)

    def test_substitution_comparison_keeps_a_case_with_the_same_id(self):
        self.case["id"] = "substitution_comparison"
        write_jsonl(self.data, [self.case])
        baseline = self.directory / "baseline"
        condition = ["--nlu-stage", "clarified"]
        values = (self.case["linguistics"]["clarified"], self.case["answer"], self.case["tool_calling"])
        replies = [provider_reply(text=json.dumps(value)) for value in values]
        self.run_stage("staged-e2e", baseline, Mock(side_effect=replies), *condition)

        output = self.directory / "replace"
        args = [*self.args, "--task", "staged-e2e", *condition, "--baseline", str(baseline),
                "--replace-stage", "t", "--max-total-cost", "0", "--output-dir", str(output)]
        with patch.object(run_benchmark, "load_api_keys") as keys, \
                patch("pizzabench.providers.request_json") as request, redirect_stdout(StringIO()):
            self.assertEqual(run_benchmark.main(args), 0)
            keys.assert_not_called()
            request.assert_not_called()
        summary = read_json(output / "summary.json")
        case_result = read_json(output / "cases" / "substitution_comparison.json")
        comparison = read_json(output / "substitution_comparison.json")
        self.assertEqual(summary["rows"][0]["result_file"], "cases/substitution_comparison.json")
        self.assertEqual(case_result["case_id"], "substitution_comparison")
        self.assertEqual(comparison["counts"], {"both_passed": 1})

    def test_reference_substitution_requires_matching_controls_and_an_eligible_baseline(self):
        baseline = self.directory / "bad_nlu"
        self.run_stage("staged-e2e", baseline, Mock(return_value=provider_reply(text="{}")))
        base_args = [*self.args, "--task", "staged-e2e", "--baseline", str(baseline), "--replace-stage", "a"]
        output = self.directory / "unpaired"
        with patch.object(run_benchmark, "load_api_keys") as keys, \
                patch("pizzabench.providers.request_json") as request, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(run_benchmark.main([*base_args, "--output-dir", str(output)]), 0)
            self.assertEqual(run_benchmark.main([*base_args, "--max-tools", "2", "--output-dir", str(self.directory / "wrong")]), 2)
            keys.assert_not_called()
            request.assert_not_called()
        comparison = read_json(output / "substitution_comparison.json")
        summary = read_json(output / "summary.json")
        self.assertEqual((summary["attempted"], summary["ineligible"], summary["not_run"]), (0, 1, 0))
        self.assertEqual(summary["attempt_records"], 0)
        self.assertFalse((output / "history" / self.case["id"]).exists())
        record = read_json(output / summary["rows"][0]["result_file"])
        self.assertEqual(record["attempts"], [])
        self.assertEqual(comparison["paired"], 0)
        self.assertIsNone(comparison["difference_percentage_points"])
        self.assertEqual(comparison["rows"][0]["transition"], "ineligible")

    def test_openai_batch_applies_output_limit_and_reports_truncation(self):
        response = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"pizzas": ['}]}]}
        folder = self.directory / "openai"
        options = ["--provider", "openai", "--task", "nlu", "--data", str(self.data)]
        with patch.object(run_benchmark, "load_api_keys", return_value={"openai": "mock-key"}), \
                patch("pizzabench.providers.request_json", return_value=response) as request, \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(run_benchmark.main([*options, "--max-output-tokens", "2048",
                                                  "--output-dir", str(folder)]), 0)
            self.assertEqual(request.call_args.args[2]["max_output_tokens"], 2048)
            summary = read_json(folder / "summary.json")
            self.assertEqual(summary["format_errors"], 1)
            self.assertEqual(summary["model_settings"]["max_output_tokens"], 2048)
            self.assertEqual(run_benchmark.main([*options, "--max-output-tokens", "1024",
                                                  "--resume", str(folder)]), 2)
            request.assert_called_once()
        output = self.directory / "analysis"
        with redirect_stdout(StringIO()):
            self.assertEqual(analyze_failures.main([str(folder), "--output-dir", str(output)]), 0)
        result = read_json(output / "failure_analysis.json")["cases"][0]["results"][0]
        self.assertEqual(result["response_stop_reasons"], {"max_output_tokens": 1})
        self.assertIn("max_output_tokens", (output / "report.html").read_text(encoding="utf-8"))

    def test_tool_use_requires_plan_and_analysis_joins_existing_case_reports(self):
        def provider(_url, _headers, body, **_):
            ready = json.loads(body["messages"][0]["content"])
            self.assertEqual(ready["plan"], self.case["tool_calling"])
            self.assertEqual(set(ready["observation"]), {"state"})
            actions = [action for action in ready["plan"] if action["tool"] != "cut"]
            return provider_reply(actions=[*actions, {"tool": "finish", "args": {}}])

        folder = self.directory / "tool"
        summary, row = self.run_stage("tool-use", folder, provider)
        self.assertEqual((summary["task"], summary["passed"]), ("Tool Use", 0))
        self.assertTrue(row["evaluation"]["outcome"]["passed"])
        self.assertFalse(row["evaluation"]["plan"]["passed"])
        e2e = self.directory / "saved_e2e.json"
        e2e.write_text(json.dumps({"task": "order_execution", "case_id": "case_test", "termination": "finished",
                                   "score": {"passed": True}, "records": [{"tool": "bake", "args": {},
                                   "response": {"ok": False, "error": "<original error>"}}]}), encoding="utf-8")
        output = self.directory / "analysis"
        with redirect_stdout(StringIO()):
            self.assertEqual(analyze_failures.main([str(folder), str(e2e), "--output-dir", str(output)]), 0)
        analysis = read_json(output / "failure_analysis.json")
        tool, end = analysis["cases"][0]["results"]
        self.assertEqual(tool["status"], "plan_mismatch")
        self.assertTrue(end["passed"])
        self.assertEqual(end["tool_errors"][0]["error"], "<original error>")
        self.assertIn("&lt;original error&gt;", (output / "report.html").read_text(encoding="utf-8"))
