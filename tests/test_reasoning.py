from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pizzabench import l_to_a
from pizzabench.data_io import read_json, read_jsonl, write_jsonl
from pizzabench.english100 import plan_from_answer
from pizzabench.game import run_plan
from pizzabench.grading import evaluate
from pizzabench.l_to_a import answer_from_form
from pizzabench.linguistics_form import from_ticks
from pizzabench.reasoning import AnswerFormatError, SCORING_VERSION, parse_answer, score_response
from scripts import run_benchmark


ROOT = Path(__file__).resolve().parents[1]


class ReasoningScoringTests(unittest.TestCase):
    def test_malformed_answers_are_not_scored_as_content_errors(self):
        for text in ('not JSON', '{"pizza_count":true,"pizzas":[{}]}',
                     '{"pizza_count":1,"pizzas":[]}',
                     '{"alternatives":[{"pizza_count":2,"pizzas":[{}]}]}',
                     '{"pizza_count":1,"pizza_count":1,"pizzas":[{}]}',
                     '{"pizza_count":1,"pizzas":[{"cuts":NaN}]}',
                     '{"pizza_count":1,"pizzas":[{"sauce":"tomato"}]}'):
            with self.subTest(text=text):
                with self.assertRaises(AnswerFormatError):
                    parse_answer(text)

    def test_scoring_ignores_order_and_respects_direction(self):
        left = {"sauce": ["pesto", "tomato"], "sauce_placement": {"pesto": "left", "tomato": "right"},
                "toppings": ["olive", "fig"], "topping_counts": {"olive": {"left": 2, "right": 1}}}
        right = {"sauce": ["tomato", "pesto"], "sauce_placement": {"pesto": "right", "tomato": "left"},
                 "toppings": ["fig", "olive"], "topping_counts": {"olive": {"left": 1, "right": 2}}}
        expected = {"pizza_count": 2, "pizzas": [left, {}]}
        actual = {"pizza_count": 2, "pizzas": [{}, right]}
        _, score = score_response(expected, json.dumps(actual))
        self.assertEqual(score["status"], "condition_mismatch")
        self.assertIn("sauce_placement", score["differences"]["fields"])
        left["allow_half_swap"] = right["allow_half_swap"] = True
        _, score = score_response(expected, "```json\n" + json.dumps(actual) + "\n```")
        self.assertTrue(score["passed"])
        alternative = {"pizza_count": 1, "pizzas": [{"sauce": ["any"]}]}
        expected_choices = {"alternatives": [expected, alternative]}
        _, score = score_response(expected_choices, json.dumps({"alternatives": [alternative, actual]}))
        self.assertTrue(score["passed"])
        _, score = score_response(expected_choices, json.dumps(actual))
        self.assertEqual(score["differences"]["alternatives"]["missing"], [alternative])


class ReasoningEquivalenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = [case for case in read_jsonl(ROOT / "data/english100/benchmark_cases.jsonl")
                     if "alternatives" not in case["answer"]]

    def find(self, condition):
        for case in self.cases:
            for index, pizza in enumerate(case["answer"]["pizzas"]):
                if condition(pizza):
                    return case, index
        self.fail("No reference pizza meets the condition")

    @staticmethod
    def changed(answer, index, change):
        value = deepcopy(answer)
        change(value["pizzas"][index])
        return value

    def test_scoring_version_marks_the_new_equivalences(self):
        self.assertEqual(SCORING_VERSION, "reasoning-a-v2")

    def test_spellings_the_kitchen_grader_cannot_tell_apart_pass(self):
        symmetric = lambda pizza: "allow_half_swap" not in pizza
        variants = {
            "explicit false": (symmetric, lambda pizza: pizza.update(allow_half_swap=False)),
            "swap of a symmetric pizza": (symmetric, lambda pizza: pizza.update(allow_half_swap=True)),
            "empty counts": (symmetric, lambda pizza: pizza.update(topping_counts={})),
            "empty topping placement left out": (lambda pizza: pizza.get("toppings") == [],
                                                 lambda pizza: pizza.pop("topping_placement")),
            "empty sauce placement added": (lambda pizza: pizza.get("sauce") == [],
                                            lambda pizza: pizza.update(sauce_placement={})),
        }
        other_execution = self.cases[-1]["execution"]
        for name, (condition, change) in variants.items():
            with self.subTest(name):
                case, index = self.find(condition)
                variant = self.changed(case["answer"], index, change)
                written, score = score_response(case["answer"], json.dumps(variant))
                self.assertEqual(score["status"], "passed", score)
                self.assertEqual(written, variant)
                _, reverse = score_response(variant, json.dumps(case["answer"]))
                self.assertTrue(reverse["passed"])
                for execution in (case["execution"], other_execution):
                    self.assertEqual(evaluate(variant, execution)["passed"],
                                     evaluate(case["answer"], execution)["passed"])

    def test_an_asymmetric_half_keeps_true_and_false_apart(self):
        case, index = self.find(lambda pizza: pizza.get("allow_half_swap") is True)
        reference = case["answer"]
        for change in (lambda pizza: pizza.update(allow_half_swap=False), lambda pizza: pizza.pop("allow_half_swap")):
            directed = self.changed(reference, index, change)
            _, score = score_response(reference, json.dumps(directed))
            self.assertEqual(score["status"], "condition_mismatch")
            mirrored = {**directed, "pizzas": [l_to_a._mirror(pizza) for pizza in directed["pizzas"]]}
            execution = run_plan(case, plan_from_answer(mirrored, case["state"]))["execution"]
            self.assertTrue(evaluate(reference, execution)["passed"])
            self.assertFalse(evaluate(directed, execution)["passed"])
        swapped = {**reference, "pizzas": [l_to_a._mirror(pizza) for pizza in reference["pizzas"]]}
        _, score = score_response(reference, json.dumps(swapped))
        self.assertTrue(score["passed"])

    def test_omitting_a_constraint_stays_different_from_stating_it(self):
        constraints = {"toppings": [], "sauce": [], "cheese": False, "dough": "regular", "cuts": 6,
                       "bake": "normal", "cheese_placement": "whole"}
        for field, value in constraints.items():
            with self.subTest(field):
                free = {"pizza_count": 1, "pizzas": [{}]}
                stated = {"pizza_count": 1, "pizzas": [{field: value}]}
                for expected, actual in ((free, stated), (stated, free)):
                    _, score = score_response(expected, json.dumps(actual))
                    self.assertEqual(score["status"], "condition_mismatch")

    def test_ill_formed_spellings_remain_format_errors(self):
        for field, value in (("allow_half_swap", "false"), ("allow_half_swap", None), ("allow_half_swap", 0),
                             ("sauce_placement", None), ("sauce_placement", []), ("topping_counts", [])):
            with self.subTest(field=field, value=value):
                text = json.dumps({"pizza_count": 1, "pizzas": [{field: value}]})
                answer, score = score_response({"pizza_count": 1, "pizzas": [{}]}, text)
                self.assertEqual((answer, score["status"]), (None, "format_error"))


class ReasoningCliTests(unittest.TestCase):
    def test_batch_sends_clarified_l_and_menu_and_persists_three_outcomes(self):
        form = from_ticks(": olive")
        expected = answer_from_form(form)
        cases = [{"id": name, "linguistics": {"initial": from_ticks(": fig"), "clarified": form},
                  "answer": expected, "question": {"order_text": "PRIVATE_QUESTION",
                  "clarification_text": "PRIVATE_CLARIFICATION"}, "source": {"recipe": "PRIVATE_RECIPE"},
                  "tool_calling": "PRIVATE_PLAN", "execution": "PRIVATE_EXECUTION"}
                 for name in ("pass", "bad_format", "wrong_condition")]
        wrong = deepcopy(expected)
        wrong["pizzas"][0]["sauce"] = ["tomato"]
        wrong["pizzas"][0]["sauce_placement"] = {"tomato": "whole"}
        answers = iter([json.dumps(expected), '{"pizza_count":2,"pizzas":[{}]}', json.dumps(wrong)])
        requests = []

        def request(_url, _headers, body, **_options):
            requests.append(deepcopy(body))
            return {"choices": [{"message": {"content": next(answers)}}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}}

        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            base = Path(directory)
            data = base / "cases.jsonl"
            output = base / "run"
            write_jsonl(data, cases)
            args = ["--task", "reasoning", "--provider", "vllm", "--model", "test-model",
                    "--data", str(data), "--request-interval", "0"]
            with patch.object(run_benchmark, "load_api_keys", return_value={"vllm": ""}), \
                    patch("pizzabench.providers.request_json", side_effect=request):
                self.assertEqual(run_benchmark.main([*args, "--output-dir", str(output)]), 0)
                self.assertEqual(run_benchmark.main([*args, "--resume", str(output)]), 0)
            self.assertEqual(len(requests), 3)
            for body in requests:
                self.assertNotIn("tools", body)
                self.assertEqual(len(body["messages"]), 1)
                prompt = body["messages"][0]["content"]
                self.assertNotIn("PRIVATE_", prompt)
                inputs = json.loads(prompt.rsplit("\n\n", 1)[-1])
                self.assertEqual(set(inputs), {"linguistics", "menu"})
                self.assertEqual(inputs["linguistics"], form)
            summary = read_json(output / "summary.json")
            self.assertEqual((summary["passed"], summary["attempted"], summary["valid_answers"]), (1, 3, 2))
            self.assertEqual((summary["format_errors"], summary["condition_mismatches"]), (1, 1))
            self.assertEqual(summary["scoring_version"], SCORING_VERSION)
            self.assertEqual(summary["controls"]["task"], "Reasoning")
            bad_format = read_json(output / "bad_format.json")
            self.assertIn("pizza_count", bad_format["score"]["errors"][0])
            self.assertIsNone(bad_format["normalized_answer"])
            wrong_condition = read_json(output / "wrong_condition.json")
            self.assertEqual(wrong_condition["response_text"], json.dumps(wrong))
            self.assertEqual(wrong_condition["normalized_answer"], wrong)
            self.assertEqual(wrong_condition["score"]["differences"]["fields"]["sauce"],
                             {"expected": ["any"], "actual": ["tomato"]})
