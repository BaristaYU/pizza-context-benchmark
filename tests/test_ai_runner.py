import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from pizzabench import ai_runner, providers
from pizzabench.ai_runner import cost_of, estimate_session, run_agent, summarise
from pizzabench.credentials import CredentialError, load_api_keys
from pizzabench.game_cli import main as cli_main
from pizzabench.game_orders import load_orders
from pizzabench.kitchen import REGION_CELLS, observable_state
from pizzabench.providers import AnthropicSession, GeminiSession, OpenAISession, ProviderError, gemini_schema


ROOT = Path(__file__).resolve().parents[1]
PLAN = json.loads((ROOT / "examples" / "mock_game_olive.json").read_text(encoding="utf-8"))
SECRET = "sk-test-secret-value"


def order(case_id="practice_olive"):
    return next(item for item in load_orders(None) if item["id"] == case_id)


class ScriptedSession:
    """Plays fixed actions one per turn, like a provider session would."""

    provider, model = "anthropic", "claude-haiku-5-5"
    settings = {"provider": "Scripted"}

    def __init__(self, actions):
        self.queue = list(actions)
        self.replies = []

    def ask(self, prompt, tools):
        self.prompt, self.tools = prompt, tools
        if not self.queue:
            return [], {"input": 10, "output": 1, "total": 11}
        return [self.queue.pop(0)], {"input": 1000, "output": 50, "total": 1050}

    def reply(self, results, idle=None):
        self.replies.append(results)

    def close(self):
        pass


class ObservableStateTest(unittest.TestCase):
    def test_s_reports_coverage_instead_of_internal_grids(self):
        pizza = {"id": 1, "topping_counts": {"olive": {"left": 2, "right": 0}},
                 "pieces": [{"kind": "olive", "x": -0.2, "y": 0}] * 2,
                 "coatings": {"tomato": list(REGION_CELLS["left"])},
                 "history": [{"key": "tomato"}]}
        state = observable_state({"ok": True, "result": pizza, "state": {"pizzas": [pizza]}})
        for value in (state["result"], state["state"]["pizzas"][0]):
            for internal in ("coatings", "history"):
                self.assertNotIn(internal, value)
            self.assertEqual(value["coverage"]["tomato"]["left"], 1.0)
            self.assertEqual(value["coverage"]["tomato"]["right"], 0.0)
            self.assertEqual(len(value["pieces"]), 2)


class RunAgentTest(unittest.TestCase):
    def test_reference_actions_finish_and_pass(self):
        session = ScriptedSession(PLAN + [{"tool": "finish", "args": {}}])
        result = run_agent(order(), session, max_requests=80)
        self.assertEqual(result["termination"], "finished")
        self.assertTrue(result["score"]["passed"])
        self.assertEqual(result["requests"], len(PLAN) + 1)
        topping_reply = json.dumps(session.replies[4])
        self.assertIn("coverage", topping_reply)
        self.assertNotIn("coatings", topping_reply)
        self.assertNotIn("pieces", topping_reply)
        self.assertIn("coatings", json.dumps(result["execution"]["final_state"]))
        self.assertEqual(result["cost"]["input"], 1000 * (len(PLAN) + 1))
        self.assertTrue(result["cost"]["priced"])

    def test_prompt_hides_answer_and_reference(self):
        session = ScriptedSession([{"tool": "finish", "args": {}}])
        run_agent(order("en100_001"), session, max_requests=2)
        self.assertIn("order_text", session.prompt)
        for hidden in ('"answer"', "recipe_text", "quality", "tool_calling", "difficulty", "clarification_text"):
            self.assertNotIn(hidden, session.prompt)

    def test_prompt_is_only_the_ready_event(self):
        session = ScriptedSession([{"tool": "finish", "args": {}}])
        run_agent(order("en100_001"), session, max_requests=2)
        event = json.loads(session.prompt)
        self.assertEqual(set(event), {"event", "protocol", "task", "environment_version", "observation", "menu"})
        self.assertIn("Hawaiian", event["menu"]["recipes"])
        self.assertEqual(event["event"], "ready")

    def test_reply_without_tool_call_only_returns_the_task_observation(self):
        class Talker(ScriptedSession):
            def reply(self, results, idle=None):
                self.idle = idle
        for reference_plan, keys in [(None, {"event", "state", "question"}), (PLAN, {"event", "state"})]:
            with self.subTest(tool_use=reference_plan is not None):
                session = Talker([])
                run_agent(order(), session, reference_plan=reference_plan, max_requests=2)
                event = json.loads(session.idle)
                self.assertEqual(event["event"], "observation")
                self.assertEqual(set(event), keys)

    def test_finish_before_boxing_is_a_tool_error_not_success(self):
        session = ScriptedSession([{"tool": "finish", "args": {}}] * 5)
        result = run_agent(order(), session, max_requests=10, max_consecutive_errors=5)
        self.assertEqual(result["termination"], "tool_error_limit")
        self.assertFalse(result["score"]["passed"] if result["score"] else False)

    def test_request_limit_marks_failure(self):
        session = ScriptedSession(PLAN[:3])
        result = run_agent(order(), session, max_requests=3)
        self.assertEqual(result["termination"], "request_limit")
        self.assertEqual(result["requests"], 3)

    def test_cost_limit_stops_before_next_request(self):
        class Expensive(ScriptedSession):
            def ask(self, prompt, tools):
                actions, _ = super().ask(prompt, tools)
                return actions, {"input": 1_000_000, "output": 0, "total": 1_000_000}
        result = run_agent(order(), Expensive(PLAN), max_requests=80, max_cost_usd=0.25)
        self.assertEqual(result["termination"], "cost_limit")
        self.assertEqual(result["requests"], 3)
        self.assertFalse(result["score"]["passed"] if result["score"] else False)

    def test_cost_limit_requires_a_price(self):
        class Unpriced(ScriptedSession):
            model = "unpriced-model"
        with self.assertRaises(ValueError):
            run_agent(order(), Unpriced([]), max_cost_usd=1)

    def test_provider_error_is_recorded_without_secret(self):
        class Failing(ScriptedSession):
            def ask(self, prompt, tools):
                raise ProviderError(429, "quota for " + SECRET)
        result = run_agent(order(), Failing([]), max_requests=3)
        self.assertEqual(result["termination"], "api_error")
        self.assertEqual(result["error_code"], 429)
        self.assertNotIn(SECRET, json.dumps(result, ensure_ascii=False))

    def test_summary_fields(self):
        result = run_agent(order(), ScriptedSession(PLAN + [{"tool": "finish", "args": {}}]), max_requests=80)
        summary = summarise(result)
        self.assertEqual(summary["passed"], True)
        self.assertEqual(summary["tool_calls"], len(PLAN) + 1)
        self.assertGreater(summary["cost_usd"], 0)


class EstimateTest(unittest.TestCase):
    class Offline:
        provider, model = "anthropic", "claude-haiku-5-5"

        def count_tokens(self, prompt, tools):
            raise ProviderError(None, "offline")

    def test_optimistic_is_below_conservative(self):
        report = estimate_session(order(), self.Offline(), max_requests=60)
        self.assertEqual(report["token_counting"], "fallback ratio")
        self.assertEqual(report["reference_plan_calls"], 10)
        self.assertLess(report["optimistic"]["total_usd"], report["conservative"]["total_usd"])
        self.assertEqual(report["conservative"]["turns"], 60)

    def test_token_counter_only_receives_initial_observation(self):
        from pizzabench.game_cli import ToolEnvironment

        case = order("en100_001")
        ready = ToolEnvironment(case).ready()
        session = self.Offline()
        with mock.patch.object(session, "count_tokens", return_value=1000) as counter:
            report = estimate_session(case, session)
        counter.assert_called_once_with(ai_runner.build_prompt(ready), ready["tools"])
        self.assertEqual(report["base_prompt_tokens"], 1000)
        self.assertEqual(report["token_counting"], "provider endpoint")

    def test_s_keeps_each_turn_small(self):
        from pizzabench.ai_runner import conversation_profile, reference_plan_for
        from pizzabench.game_cli import ToolEnvironment
        case = order()
        plan = reference_plan_for(case, ToolEnvironment(case).session.kitchen.snapshot())
        self.assertLess(max(turn["response"] for turn in conversation_profile(case, plan)), 3000)

    def test_estimate_handles_unconstrained_and_unsynthesizable_toppings(self):
        case = order()
        case["answer"] = {"pizza_count": 1, "pizzas": [{"toppings": ["olive"]}]}
        estimate = estimate_session(case, self.Offline())
        self.assertEqual(estimate["profile_source"], "verified_plan")
        self.assertIsInstance(estimate["optimistic"]["total_usd"], float)

        case["answer"]["pizzas"][0]["topping_counts"] = {"olive": {"left": 2, "right": 1}}
        estimate = estimate_session(case, self.Offline())
        self.assertEqual(estimate["profile_source"], "initial_observation")
        self.assertIsNone(estimate["reference_plan_calls"])
        self.assertIsNone(estimate["optimistic"]["total_usd"])
        self.assertIsInstance(estimate["conservative"]["total_usd"], float)

    def test_unpriced_model_reports_no_cost(self):
        self.assertFalse(cost_of([{"input": 1, "output": 1, "total": 2}], "openai", "unknown-model")["priced"])

    def test_published_price_changes_apply_on_the_effective_date(self):
        before = date(2026, 11, 30)
        after = date(2026, 12, 1)
        config = ai_runner.load_config()
        self.assertEqual(ai_runner.model_price("gemini", "gemini-4-carbon", config, on_date=before),
                         {"input": 2.0, "output": 10.0})
        self.assertEqual(ai_runner.model_price("gemini", "gemini-4-carbon", config, on_date=after),
                         {"input": 4.0, "output": 20.0})
        self.assertEqual(ai_runner.model_price("openai", "gpt-5.6-sol", config, on_date=before),
                         {"input": 4.0, "output": 20.0})
        self.assertIsNone(ai_runner.model_price("openai", "gpt-5.6-sol", config, on_date=after))


class ProviderShapeTest(unittest.TestCase):
    """Request bodies and response parsing, with the network replaced by a recorder."""

    tools = [{"name": "place_topping", "description": "Place one topping.",
              "parameters": {"type": "object", "properties": {"pizza": {"type": "integer", "minimum": 1}},
                             "required": ["pizza"], "additionalProperties": False}},
             {"name": "finish", "description": "Finish.",
              "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}]

    def capture(self, response):
        calls = []

        def fake(url, headers, body=None, **_):
            calls.append({"url": url, "headers": headers, "body": json.loads(json.dumps(body))})
            return response
        return calls, mock.patch.object(providers, "request_json", side_effect=fake)

    def test_gemini_declarations_and_signature_round_trip(self):
        content = {"role": "model", "parts": [{"text": "Dough before toppings.", "thought": True},
                                              {"functionCall": {"name": "place_topping", "args": {"pizza": 1}},
                                               "thoughtSignature": "sig"}]}
        calls, patch = self.capture({"candidates": [{"content": content}],
                                     "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3,
                                                       "thoughtsTokenCount": 2, "totalTokenCount": 12}})
        session = GeminiSession(SECRET, "gemini-3.1-flash-lite")
        with patch:
            actions, usage = session.ask("prompt", self.tools)
            session.reply([{"ok": True}])
            session.ask("prompt", self.tools)
        declarations = calls[0]["body"]["tools"][0]["functionDeclarations"]
        self.assertEqual(declarations[0]["parameters"]["type"], "OBJECT")
        self.assertNotIn("additionalProperties", json.dumps(declarations))
        self.assertNotIn("parameters", declarations[1])
        self.assertEqual(actions, [{"tool": "place_topping", "args": {"pizza": 1}}])
        self.assertEqual(session.last_output["reasoning"], "Dough before toppings.")
        self.assertEqual(calls[0]["body"]["generationConfig"], {"thinkingConfig": {"includeThoughts": True}})
        self.assertEqual(usage["output"], 5)
        self.assertEqual(calls[1]["body"]["contents"][1], content)
        self.assertEqual(calls[1]["body"]["contents"][2]["parts"][0]["functionResponse"]["name"], "place_topping")
        self.assertNotIn(SECRET, json.dumps([c["body"] for c in calls]))

    def test_openai_responses_resend_encrypted_reasoning(self):
        output = [{"type": "reasoning", "id": "rs_1", "encrypted_content": "enc",
                   "summary": [{"type": "summary_text", "text": "Make the dough first."}]},
                  {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "place_topping",
                   "arguments": "{\"pizza\": 1}"}]
        calls, patch = self.capture({"output": output,
                                     "usage": {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13}})
        session = OpenAISession(SECRET, "gpt-5.4-nano")
        with patch:
            actions, usage = session.ask("prompt", self.tools)
            session.reply([{"ok": True}])
            session.ask("prompt", self.tools)
        body = calls[0]["body"]
        self.assertTrue(calls[0]["url"].endswith("/responses"))
        self.assertEqual(body["tools"][0], {"type": "function", "name": "place_topping", "description": "Place one topping.",
                                            "parameters": self.tools[0]["parameters"]})
        self.assertEqual((body["store"], body["parallel_tool_calls"]), (False, True))
        self.assertEqual(body["include"], ["reasoning.encrypted_content"])
        self.assertEqual(actions, [{"tool": "place_topping", "args": {"pizza": 1}}])
        self.assertEqual(session.last_output["reasoning"], "Make the dough first.")
        second = calls[1]["body"]["input"]
        self.assertEqual(second[1:3], output)
        self.assertEqual(second[3], {"type": "function_call_output", "call_id": "call_1", "output": "{\"ok\": true}"})
        self.assertEqual(usage["input"], 9)

    def test_anthropic_tool_results_keep_content(self):
        content = [{"type": "thinking", "thinking": "Spread first.", "signature": "s"},
                   {"type": "tool_use", "id": "toolu_1", "name": "place_topping", "input": {"pizza": 1}}]
        calls, patch = self.capture({"content": content, "stop_reason": "tool_use",
                                     "usage": {"input_tokens": 11, "output_tokens": 6,
                                               "cache_read_input_tokens": 2}})
        session = AnthropicSession(SECRET, "claude-haiku-5-5", effort="low")
        with patch:
            actions, usage = session.ask("prompt", self.tools)
            session.reply([{"ok": True}])
            session.ask("prompt", self.tools)
        body = calls[0]["body"]
        self.assertEqual(body["tools"][0]["input_schema"]["type"], "object")
        self.assertEqual(body["tool_choice"], {"type": "auto"})
        self.assertEqual(body["output_config"], {"effort": "low"})
        self.assertEqual(body["thinking"], {"type": "adaptive", "display": "summarized"})
        self.assertEqual(session.last_output["reasoning"], "Spread first.")
        self.assertEqual(calls[0]["headers"]["anthropic-version"], providers.ANTHROPIC_VERSION)
        second = calls[1]["body"]["messages"]
        self.assertEqual(second[1], {"role": "assistant", "content": content})
        self.assertEqual(second[2]["content"][0]["tool_use_id"], "toolu_1")
        self.assertEqual(actions, [{"tool": "place_topping", "args": {"pizza": 1}}])
        self.assertEqual(usage["input"], 13)
        self.assertNotIn(SECRET, json.dumps([c["body"] for c in calls]))

    def test_vllm_sends_card_sampling_and_keeps_reasoning(self):
        message = {"role": "assistant", "content": None, "reasoning_content": "plan the dough first",
                   "tool_calls": [{"id": "c1", "type": "function",
                                   "function": {"name": "place_topping", "arguments": "{\"pizza\": 1}"}}]}
        calls, patch = self.capture({"choices": [{"message": message}], "usage": {}})
        session = providers.VLLMSession("", "Qwen/Qwen3.6-27B", base_url="http://gpu:8000/v1",
                                        sampling={"temperature": 1.0, "top_k": 20},
                                        chat_template_kwargs={"preserve_thinking": True})
        with patch:
            session.ask("prompt", self.tools)
            session.reply([{"ok": True}])
            session.ask("prompt", self.tools)
        self.assertTrue(calls[0]["url"].startswith("http://gpu:8000/v1/chat/completions"))
        self.assertEqual(calls[0]["headers"], {})
        self.assertEqual((calls[0]["body"]["temperature"], calls[0]["body"]["top_k"]), (1.0, 20))
        self.assertEqual(calls[0]["body"]["chat_template_kwargs"], {"preserve_thinking": True})
        self.assertEqual(calls[1]["body"]["messages"][1]["reasoning_content"], "plan the dough first")

    def test_shared_reasoning_level_maps_to_each_service(self):
        _, patch = self.capture({"candidates": [{"content": {"parts": []}}], "output": [], "content": [],
                                 "stop_reason": "end_turn", "usage": {}})
        with patch as recorder:
            GeminiSession(SECRET, "gemini-3.1-flash-lite", reasoning_effort="low").ask("p", self.tools)
            OpenAISession(SECRET, "gpt-5.4-nano", reasoning_effort="low").ask("p", self.tools)
            AnthropicSession(SECRET, "claude-haiku-5-5", reasoning_effort="low").ask("p", self.tools)
        gemini, openai, anthropic = (call.kwargs.get("body") if "body" in call.kwargs else call.args[2]
                                     for call in recorder.call_args_list)
        self.assertEqual(gemini["generationConfig"]["thinkingConfig"]["thinkingLevel"], "low")
        self.assertEqual(openai["reasoning"], {"summary": "auto", "effort": "low"})
        self.assertEqual(anthropic["output_config"], {"effort": "low"})

    def test_sampling_seed_is_only_sent_to_supported_apis(self):
        response = {"candidates": [{"content": {"parts": []}}], "output": [], "content": [],
                    "choices": [{"message": {"content": ""}}]}
        calls, patch = self.capture(response)
        with patch:
            for provider in providers.PROVIDERS:
                with self.subTest(provider=provider):
                    session = providers.create_session(provider, SECRET, "test-model", seed=0,
                                                       pacer=providers.RequestPacer(0))
                    try:
                        session.ask("prompt", [])
                        body = calls[-1]["body"]
                        if provider == "gemini":
                            body = body["generationConfig"]
                        seed = session.settings["sampling_seed"]
                        if provider in {"gemini", "vllm"}:
                            self.assertEqual(body["seed"], 0)
                            self.assertEqual(seed, {"requested": 0, "value": 0, "status": "configured"})
                        else:
                            self.assertNotIn("seed", body)
                            self.assertEqual(seed, {"requested": 0, "value": None, "status": "unsupported"})
                    finally:
                        session.close()

    def test_anthropic_refusal_is_a_model_response_without_runnable_tools(self):
        content = [{"type": "thinking", "thinking": "", "signature": "opaque-signature"},
                   {"type": "text", "text": "I cannot continue"},
                   {"type": "tool_use", "id": "toolu_1", "name": "create", "input": {"dough": "regular"}}]
        response = {"content": content, "stop_reason": "refusal",
                    "usage": {"input_tokens": 120, "output_tokens": 6},
                    "stop_details": {"type": "refusal", "category": "cyber", "explanation": "Declined.",
                                     "fallback_credit_token": "opaque-credit", "future_private_field": "opaque-other"}}
        _, patch = self.capture(response)
        session = AnthropicSession(SECRET, "claude-haiku-5-5")
        with patch:
            actions, usage = session.ask("prompt", self.tools)
        self.assertEqual((actions, session.pending), ([], []))
        self.assertEqual((usage["input"], usage["output"], usage["total"]), (120, 6, 126))
        output = session.last_output
        self.assertEqual((output["refused"], output["stop_reason"], output["text"]),
                         (True, "refusal", "I cannot continue"))
        self.assertEqual(output["stop_details"], {"type": "refusal", "category": "cyber", "explanation": "Declined."})
        self.assertNotIn("opaque-", json.dumps(output))
        self.assertEqual(providers.readable({"fallback_credit_token": "opaque-credit"}),
                         {"fallback_credit_token": "<암호화된 값 13자>"})
        for empty in ({"stop_reason": "refusal"}, {"stop_reason": "refusal", "content": None}):
            _, patch = self.capture(empty)
            session = AnthropicSession(SECRET, "claude-haiku-5-5")
            with patch:
                self.assertEqual(session.ask("prompt", self.tools)[0], [])
            self.assertEqual((session.last_output["refused"], session.last_output["stop_details"]), (True, None))
        _, patch = self.capture({"stop_reason": "end_turn"})
        with patch, self.assertRaises(ProviderError):
            AnthropicSession(SECRET, "claude-haiku-5-5").ask("prompt", self.tools)

    def test_gemini_blocks_inside_a_successful_response_are_refusals(self):
        call = {"functionCall": {"name": "create", "args": {"dough": "regular"}}}
        ratings = [{"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "probability": "HIGH", "blocked": True}]
        responses = {
            "prompt blocked": ({"promptFeedback": {"blockReason": "SAFETY", "safetyRatings": ratings},
                                "usageMetadata": {"promptTokenCount": 120, "totalTokenCount": 120}},
                               {"type": "refusal", "blockReason": "SAFETY", "safetyRatings": ratings}, (120, 0, 120)),
            "candidate stopped without content": (
                {"candidates": [{"finishReason": "SAFETY"}],
                 "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 6, "totalTokenCount": 126}},
                {"type": "refusal", "finishReason": "SAFETY"}, (120, 6, 126)),
            "candidate stopped with a partial call": (
                {"candidates": [{"finishReason": "SAFETY", "content": {"role": "model", "parts": [call]}}],
                 "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 6, "totalTokenCount": 126}},
                {"type": "refusal", "finishReason": "SAFETY"}, (120, 6, 126)),
        }
        for name, (response, details, tokens) in responses.items():
            with self.subTest(name):
                calls, patch = self.capture(response)
                session = GeminiSession(SECRET, "gemini-3.1-flash-lite")
                with patch:
                    actions, usage = session.ask("prompt", self.tools)
                self.assertEqual((actions, session.pending), ([], []))
                self.assertEqual((usage["input"], usage["output"], usage["total"]), tokens)
                self.assertEqual((session.last_output["refused"], session.last_output["stop_reason"],
                                  session.last_output["stop_details"]), (True, "SAFETY", details))
                self.assertNotIn("safetySettings", calls[0]["body"])
        usage_metadata = {"promptTokenCount": 120, "candidatesTokenCount": 6, "totalTokenCount": 126}
        for reason in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY",
                       "IMAGE_PROHIBITED_CONTENT", "IMAGE_RECITATION", "ESCALATION"):
            with self.subTest(reason):
                _, patch = self.capture({"candidates": [{"finishReason": reason}], "usageMetadata": usage_metadata})
                session = GeminiSession(SECRET, "gemini-3.1-flash-lite")
                with patch:
                    actions, usage = session.ask("prompt", self.tools)
                self.assertEqual((actions, usage["total"], session.last_output["refused"]), ([], 126, True))
                self.assertEqual((session.last_output["stop_reason"], session.last_output["stop_details"]),
                                 (reason, {"type": "refusal", "finishReason": reason}))
        for reason in ("MAX_TOKENS", "MALFORMED_FUNCTION_CALL", "LANGUAGE", "OTHER"):
            with self.subTest(unchanged=reason):
                partial = {"finishReason": reason, "content": {"role": "model", "parts": [call]}}
                _, patch = self.capture({"candidates": [partial], "usageMetadata": usage_metadata})
                session = GeminiSession(SECRET, "gemini-3.1-flash-lite")
                with patch:
                    actions, _ = session.ask("prompt", self.tools)
                self.assertEqual(actions, [{"tool": "create", "args": {"dough": "regular"}}])
                self.assertNotIn("refused", session.last_output)
        for name, response in (
                ("limit without content", {"candidates": [{"finishReason": "MAX_TOKENS"}]}),
                ("unused block value", {"promptFeedback": {"blockReason": "BLOCK_REASON_UNSPECIFIED"}}),
                ("empty response", {})):
            with self.subTest(name):
                _, patch = self.capture(response)
                with patch, self.assertRaises(ProviderError):
                    GeminiSession(SECRET, "gemini-3.1-flash-lite").ask("prompt", self.tools)

    def test_openai_refusal_content_is_a_refusal_not_an_empty_answer(self):
        response = {"status": "completed", "usage": {"input_tokens": 120, "output_tokens": 6, "total_tokens": 126},
                    "output": [{"type": "message", "role": "assistant",
                                "content": [{"type": "refusal", "refusal": "I cannot help with that."}]},
                               {"type": "function_call", "call_id": "c1", "name": "create",
                                "arguments": "{\"dough\": \"regular\"}"}]}
        _, patch = self.capture(response)
        session = OpenAISession(SECRET, "gpt-5.4-nano")
        with patch:
            actions, usage = session.ask("prompt", self.tools)
        self.assertEqual((actions, session.pending), ([], []))
        self.assertEqual((usage["input"], usage["output"], usage["total"]), (120, 6, 126))
        output = session.last_output
        self.assertEqual((output["refused"], output["stop_reason"], output["text"]), (True, "completed", ""))
        self.assertEqual(output["stop_details"], {"type": "refusal", "refusal": "I cannot help with that."})
        self.assertEqual(output["raw"][0]["content"][0]["type"], "refusal")
        ordinary = {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": "I cannot help with that."}]}]}
        _, patch = self.capture(ordinary)
        session = OpenAISession(SECRET, "gpt-5.4-nano")
        with patch:
            session.ask("prompt", self.tools)
        self.assertNotIn("refused", session.last_output)

    def test_openai_content_filter_stop_is_a_refusal_but_other_incomplete_stops_are_not(self):
        call = {"type": "function_call", "call_id": "c1", "name": "create", "arguments": "{\"dough\": \"regular\"}"}
        partial = {"type": "message", "content": [{"type": "output_text", "text": "partial"}]}
        filtered = {"status": "incomplete", "incomplete_details": {"reason": "content_filter"},
                    "usage": {"input_tokens": 120, "output_tokens": 6, "total_tokens": 126}}
        for name, response, text in (("partial answer and call", {**filtered, "output": [partial, call]}, "partial"),
                                     ("no output", filtered, "")):
            with self.subTest(name):
                _, patch = self.capture(response)
                session = OpenAISession(SECRET, "gpt-5.4-nano")
                with patch:
                    actions, usage = session.ask("prompt", self.tools)
                self.assertEqual((actions, session.pending), ([], []))
                self.assertEqual((usage["input"], usage["output"], usage["total"]), (120, 6, 126))
                output = session.last_output
                self.assertEqual((output["refused"], output["stop_reason"], output["text"]),
                                 (True, "content_filter", text))
                self.assertEqual(output["stop_details"], {"type": "refusal", "incomplete_reason": "content_filter"})
        limit = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
        for name, response in (("output limit", {**limit, "output": [call]}),
                               ("completed", {"status": "completed", "output": [call]})):
            with self.subTest(unchanged=name):
                _, patch = self.capture(response)
                session = OpenAISession(SECRET, "gpt-5.4-nano")
                with patch:
                    actions, _ = session.ask("prompt", self.tools)
                self.assertEqual(actions, [{"tool": "create", "args": {"dough": "regular"}}])
                self.assertNotIn("refused", session.last_output)
        for response in (limit, {"status": "failed", "incomplete_details": {"reason": "content_filter"}}):
            _, patch = self.capture(response)
            with patch, self.assertRaises(ProviderError):
                OpenAISession(SECRET, "gpt-5.4-nano").ask("prompt", self.tools)

    def test_filtered_partial_tool_calls_never_reach_the_kitchen(self):
        replies = {
            "openai": (OpenAISession, "gpt-5.4-nano", {
                "status": "incomplete", "incomplete_details": {"reason": "content_filter"},
                "usage": {"input_tokens": 120, "output_tokens": 6, "total_tokens": 126},
                "output": [{"type": "function_call", "call_id": "c1", "name": "create",
                            "arguments": "{\"dough\": \"regular\"}"}]}),
            "gemini": (GeminiSession, "gemini-3.1-flash-lite", {
                "candidates": [{"finishReason": "PROHIBITED_CONTENT", "content": {"role": "model", "parts": [
                    {"functionCall": {"name": "create", "args": {"dough": "regular"}}}]}}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 6, "totalTokenCount": 126}}),
        }
        for name, (session_class, model, response) in replies.items():
            with self.subTest(name):
                calls, patch = self.capture(response)
                with patch:
                    result = run_agent(order(), session_class(SECRET, model))
                self.assertEqual((len(calls), result["termination"], result["error"]), (1, "model_refusal", None))
                self.assertEqual((result["tool_calling"], result["execution"]["trace"]), ([], []))
                self.assertEqual((result["cost"]["input"], result["cost"]["output"]), (120, 6))

    def test_the_shared_runner_ends_on_a_refusal_without_running_its_tools(self):
        response = {"content": [{"type": "tool_use", "id": "toolu_1", "name": "create",
                                 "input": {"dough": "regular"}}],
                    "stop_reason": "refusal", "usage": {"input_tokens": 120, "output_tokens": 6},
                    "stop_details": {"type": "refusal", "category": None, "fallback_credit_token": "opaque-credit"}}
        for observe_image in (None, lambda: ("aW1hZ2U=", {"width": 1, "height": 1})):
            with self.subTest(screen=observe_image is not None):
                calls, patch = self.capture(response)
                with patch:
                    result = run_agent(order(), AnthropicSession(SECRET, "claude-haiku-5-5"),
                                       observe_image=observe_image)
                self.assertEqual(len(calls), 1)
                self.assertEqual((result["termination"], result["error"], result["error_code"]),
                                 ("model_refusal", None, None))
                self.assertEqual((result["requests"], result["tool_calling"], result["execution"]["trace"]),
                                 (1, [], []))
                self.assertEqual((result["score"], result["evaluation"]), (None, None))
                self.assertEqual((result["cost"]["input"], result["cost"]["output"]), (120, 6))
                self.assertGreater(result["cost"]["total_usd"], 0)
                turn = result["turns"][0]
                self.assertEqual((turn["stop_reason"], turn["stop_details"], turn["calls"]),
                                 ("refusal", {"type": "refusal", "category": None}, []))
                self.assertEqual(turn["raw_reply"][0]["name"], "create")
                self.assertNotIn("opaque-credit", json.dumps(result, ensure_ascii=False))

    def test_text_only_requests_do_not_declare_tools(self):
        response = {"candidates": [{"content": {"parts": [{"text": "{}"}]}}],
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}],
                    "content": [{"type": "text", "text": "{}"}],
                    "choices": [{"message": {"content": "{}"}}]}
        calls, patch = self.capture(response)
        with patch:
            for provider, session_class in providers.SESSIONS.items():
                with self.subTest(provider=provider):
                    session = session_class(SECRET, "test-model")
                    actions, _ = session.ask("prompt", [])
                    self.assertEqual(actions, [])
                    self.assertEqual(session.last_output["text"], "{}")
                    self.assertTrue(calls[-1]["body"].keys().isdisjoint(
                        {"tools", "tool_choice", "toolConfig", "parallel_tool_calls"}))

    def test_gemini_schema_keeps_supported_keywords(self):
        schema = gemini_schema({"type": "array", "items": {"type": "number"}, "minItems": 2,
                                "additionalProperties": False, "$schema": "x"})
        self.assertEqual(schema, {"type": "ARRAY", "items": {"type": "NUMBER"}, "minItems": 2})


class CredentialTest(unittest.TestCase):
    def write(self, data):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(data, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_family_names_and_environment_names_resolve(self):
        path = self.write({"gemini": "g", "gpt": "o", "ANTHROPIC_API_KEY": "a"})
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_api_keys(path), {"gemini": "g", "openai": "o", "anthropic": "a", "vllm": ""})

    def test_project_key_names_precede_older_file_aliases(self):
        path = self.write({"pizza_gpt_api": "gpt-key", "pizza_gemini_api": "gemini-key",
                           "pizza_claude_api": "claude-key", "pizza_vllm_api": "local-key",
                           "gpt": "old-file-key", "vllm": "old-local-key"})
        self.assertEqual(load_api_keys(path, use_environment=False),
                         {"openai": "gpt-key", "gemini": "gemini-key", "anthropic": "claude-key", "vllm": "local-key"})
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "env-key"}, clear=True):
            self.assertEqual(load_api_keys(path)["openai"], "env-key")

    def test_environment_wins_and_missing_key_message_has_no_values(self):
        path = self.write({"claude": SECRET})
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "from-env"}, clear=True):
            self.assertEqual(load_api_keys(path)["anthropic"], "from-env")
            with self.assertRaises(CredentialError) as raised:
                load_api_keys(path, required=["openai"])
        self.assertNotIn(SECRET, str(raised.exception))
        self.assertIn("OPENAI_API_KEY", str(raised.exception))


class CliTest(unittest.TestCase):
    def test_model_run_through_cli_saves_report(self):
        session = ScriptedSession(PLAN + [{"tool": "finish", "args": {}}])
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": SECRET}, clear=True), \
                mock.patch.object(providers, "SESSIONS", {"anthropic": lambda key, model, **_: session}), \
                mock.patch("sys.stdout"):
            output = Path(folder) / "run.json"
            code = cli_main(["--case", "practice_olive", "--ai-provider", "anthropic", "--request-interval", "0",
                             "--max-requests", "80", "--api-keys", str(Path(folder) / "none.json"),
                             "--output", str(output)])
            saved = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(saved["termination"], "finished")
        self.assertEqual(saved["reproducibility"]["repeat_index"], 1)
        self.assertEqual(saved["reproducibility"]["sampling_seed"]["status"], "unsupported")
        self.assertNotIn(SECRET, json.dumps(saved, ensure_ascii=False))

    def test_single_case_cli_rejects_nonfinite_cost_before_loading_keys(self):
        with mock.patch("pizzabench.credentials.load_api_keys") as keys, mock.patch("sys.stderr"):
            self.assertEqual(cli_main(["--ai-provider", "anthropic", "--max-cost", "nan"]), 2)
            keys.assert_not_called()

    def test_stdin_protocol_unchanged_without_model_flags(self):
        with mock.patch("sys.stdin", iter([])), mock.patch("sys.stdout") as stdout:
            self.assertEqual(cli_main(["--case", "practice_olive"]), 1)
        first = json.loads(stdout.write.call_args_list[0].args[0])
        self.assertEqual(first["event"], "ready")


if __name__ == "__main__":
    unittest.main()
