"""Run E2E and independent benchmark stages."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from threading import Event

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from pizzabench import ai_runner, computer_use, dataset_record, reference_substitution, staged_e2e
from pizzabench.batch import RESULTS_ROOT
from pizzabench.batch_engine import preflight_cases, run_batch
from pizzabench.batch_report import case_passed
from pizzabench.controls import STRUCTURED_TASKS, TASK_NAMES
from pizzabench.credentials import KEY_FILE, CredentialError, load_api_keys
from pizzabench.data_io import read_jsonl
from pizzabench.english100 import DATA
from pizzabench.game_cli import REASONING_LEVELS, model_options
from pizzabench.game_orders import PRACTICE, load_orders
from pizzabench.providers import PROVIDERS, ProviderError, RequestPacer, create_session


DEFAULT_MAX_CASES = 10


def select_cases(options):
    if options.task != "e2e":
        orders = read_jsonl(options.data or DATA / "benchmark_cases.jsonl")
    else:
        orders = load_orders(options.data)
        if not options.include_practice:
            practice = {order["id"] for order in PRACTICE}
            orders = [order for order in orders if order["id"] not in practice]
    limit = options.max_cases
    if options.cases is not None:
        wanted = [value.strip() for value in options.cases.split(",") if value.strip()]
        if not wanted:
            raise ValueError("--cases needs at least one case ID")
        repeated = sorted({case_id for case_id in wanted if wanted.count(case_id) > 1})
        if repeated:
            raise ValueError("Repeated case in --cases: " + ", ".join(repeated))
        by_id = {order["id"]: order for order in orders}
        missing = [case_id for case_id in wanted if case_id not in by_id]
        if missing:
            raise ValueError("Unknown case: " + ", ".join(missing))
        orders = [by_id[case_id] for case_id in wanted]
    elif limit is None:
        limit = DEFAULT_MAX_CASES
    return orders[:limit]


def session_options(options):
    return {**model_options(options, options.provider),
            **ai_runner.session_options_for(options.provider, options.model, base_url=options.base_url)}


def estimate(cases, options, key, rules):
    """Optimistic and conservative cost for the selected cases without a model request."""
    session = create_session(options.provider, key, options.model, pacer=RequestPacer(0.3),
                             **session_options(options))
    rows = []
    try:
        for case in cases:
            plan = case["tool_calling"] if options.task == "tool-use" else None
            report = ai_runner.estimate_session(case, session, plan=plan, rules=rules, max_requests=options.max_requests)
            rows.append({"case_id": case["id"], "reference_plan_calls": report["reference_plan_calls"],
                         "optimistic_usd": report["optimistic"]["total_usd"],
                         "conservative_usd": report["conservative"]["total_usd"],
                         "profile_source": report["profile_source"], "profile_error": report["profile_error"],
                         "token_counting": report["token_counting"]})
    finally:
        session.close()
    totals = {}
    for field in ("optimistic_usd", "conservative_usd"):
        amounts = [row[field] for row in rows]
        totals[field] = round(sum(amounts), 6) if all(amount is not None for amount in amounts) else None
    return {"provider": options.provider, "model": options.model, "cases": len(rows),
            **totals,
            "assumption": "재생 검증 계획을 기준으로 추정합니다. 계획을 만들지 못한 문항은 초기 주방 관측의 크기로 근사합니다.",
            "rows": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pizza Context Benchmark batch runner")
    parser.add_argument("--task", choices=list(TASK_NAMES), default="e2e")
    parser.add_argument("--nlu-stage", choices=["initial", "clarified"], default=None,
                        help="NLU and Staged E2E input condition (default: initial)")
    parser.add_argument("--replace-stage", type=str.lower, choices=list(reference_substitution.STAGE_NAMES),
                        help="Replace one Staged E2E output with the reference L, A or T")
    parser.add_argument("--baseline", type=Path, help="Saved Staged E2E run for --replace-stage")
    parser.add_argument("--provider", choices=list(PROVIDERS), default="gemini")
    parser.add_argument("--model", help="Exact model ID; defaults to configs/agent_models.json")
    parser.add_argument("--data", type=Path, help="Q-SLATE JSONL; default is the English 100 set")
    parser.add_argument("--official", action="store_true",
                        help="Require approved L/A and an up-to-date regenerated dataset before any model request")
    parser.add_argument("--cases", help="Comma-separated case IDs, in order")
    parser.add_argument("--include-practice", action="store_true", help="Also run the four Korean practice orders")
    parser.add_argument("--api-keys", type=Path, default=KEY_FILE)
    parser.add_argument("--base-url", help="vLLM server address; default from configs/agent_models.json")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--estimate-cost", action="store_true", help="Print a cost estimate and exit")
    parser.add_argument("--rules", action="store_true", help="Put docs/pizza_domain_rules.md before the ready event")
    parser.add_argument("--max-cases", type=int,
                        help=f"Case limit; without --cases the default is {DEFAULT_MAX_CASES}, with --cases all are run")
    parser.add_argument("--max-requests", type=int, default=60)
    parser.add_argument("--max-tools", type=int, default=150)
    parser.add_argument("--max-seconds", type=int, default=900)
    parser.add_argument("--max-cost", type=float, help="USD budget per case")
    parser.add_argument("--max-total-cost", type=float, help="USD budget for this invocation")
    parser.add_argument("--seed", type=int, help="Model sampling seed, when supported by the API")
    parser.add_argument("--repeat-index", type=int, help="Index of this run in the experiment, starting at 1")
    parser.add_argument("--repeat-count", type=int, help="Planned number of runs, for the manifest")
    parser.add_argument("--max-output-tokens", type=int, help="Output limit for Anthropic and OpenAI")
    parser.add_argument("--reasoning-effort", choices=["default", *REASONING_LEVELS], default="medium")
    parser.add_argument("--request-interval", type=float, default=3)
    parser.add_argument("--request-timeout", type=float, default=60)
    options = parser.parse_args(argv)
    limits = (options.max_cases, options.max_requests, options.max_tools, options.max_seconds)
    if min(value for value in limits if value is not None) < 1:
        parser.error("Limits must be positive")
    if options.resume and options.output_dir:
        parser.error("--resume and --output-dir are mutually exclusive")
    stage = STRUCTURED_TASKS.get(options.task)
    if options.task != "e2e" and (options.rules or options.include_practice):
        parser.error("--rules and --include-practice apply to E2E")
    if options.official and options.include_practice:
        parser.error("--official runs benchmark cases only; remove --include-practice")
    if options.nlu_stage is not None and options.task not in {"nlu", "staged-e2e"}:
        parser.error("--nlu-stage applies to NLU and Staged E2E")
    if options.baseline or options.replace_stage:
        if options.task != "staged-e2e" or not (options.baseline and options.replace_stage):
            parser.error("--baseline and --replace-stage are used together with --task staged-e2e")
    nlu_stage = options.nlu_stage or "initial"
    stop = Event()

    def progress(event):
        if event["kind"] == "batch_progress":
            report = event["report"]
            cost = (report.get("cost") or {}).get("total_usd")
            failed_stage = f" stage={report['failed_stage']}" if report.get("failed_stage") else ""
            print(f"[{event['index']}/{event['total']}] {event['case_id']} {report['termination']} "
                  f"passed={case_passed(report, TASK_NAMES[options.task])} preserved={event['preserved']} "
                  f"requests={report.get('requests', 0)} cost={'-' if cost is None else f'${cost:.4f}'}{failed_stage}",
                  flush=True)

    try:
        ai_runner.validate_cost_limit(options.max_cost, name="--max-cost")
        ai_runner.validate_cost_limit(options.max_total_cost, name="--max-total-cost")
        config = ai_runner.load_config()
        options.model = options.model or config["default_models"].get(options.provider)
        if not options.model:
            raise ValueError("--model을 지정하세요.")
        cases = select_cases(options)
        data_record = dataset_record.run_record(cases, options.data or DATA / "benchmark_cases.jsonl",
                                                official=options.official)
        substitution = None
        if options.baseline:
            substitution = reference_substitution.load_baseline(options.baseline, cases,
                                                                replace_stage=options.replace_stage,
                                                                nlu_stage=nlu_stage, provider=options.provider,
                                                                model=options.model)
        if stage and options.estimate_cost:
            stage_options = {"stage": nlu_stage} if options.task == "nlu" else {}
            print(json.dumps(stage.estimate_cost(cases, options.provider, options.model, config, **stage_options),
                             ensure_ascii=False, indent=2))
            return 0
        if options.task == "computer-use" and options.estimate_cost:
            value = computer_use.estimate_cost(cases, options.provider, options.model, config,
                                               max_requests=options.max_requests)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 0
        if options.task == "staged-e2e" and options.estimate_cost:
            value = staged_e2e.estimate_cost(cases, options.provider, options.model, config,
                                              nlu_stage=nlu_stage, max_requests=options.max_requests,
                                              substitution=substitution)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 0
        key = ""
        if reference_substitution.uses_model(substitution):
            required = [] if options.provider == "vllm" else [options.provider]
            key = load_api_keys(options.api_keys, required=required)[options.provider]
        rules = ai_runner.read_rules() if options.rules else None
        if options.estimate_cost:
            if options.task == "tool-use":
                preflight_cases(cases, task="tool-use")
            print(json.dumps(estimate(cases, options, key, rules), ensure_ascii=False, indent=2))
            return 0
        prefix = f"nlu_{nlu_stage}" if options.task == "nlu" else (
            "run" if options.task == "e2e" else options.task.replace("-", "_"))
        if substitution:
            prefix = f"{prefix}_replace_{options.replace_stage}"
        folder = options.resume or options.output_dir or RESULTS_ROOT / datetime.now().strftime(f"{prefix}_%Y%m%d_%H%M%S_%f")
        result = run_batch(cases, options.provider, options.model, key, folder, resume=bool(options.resume),
                           request_interval=options.request_interval, max_requests=options.max_requests,
                           max_tools=options.max_tools, max_seconds=options.max_seconds,
                           max_cost_usd=options.max_cost, max_total_cost_usd=options.max_total_cost,
                           rules=rules, session_options=session_options(options), stop=stop,
                           on_event=progress, config=config, task=options.task, nlu_stage=nlu_stage,
                           substitution=substitution, repeat_index=options.repeat_index, repeat_count=options.repeat_count,
                           data_record=data_record)
    except (CredentialError, ValueError, ProviderError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("입력 파일 또는 결과 폴더를 확인하세요.", file=sys.stderr)
        return 2
    summary = result["summary"]
    print(f"passed {summary['passed']}/{summary['attempted']} · stop={summary.get('batch_stop_reason')} "
          f"· estimated ${summary.get('cumulative_cost_usd', 0):.4f}", flush=True)
    if stage:
        print(f"format_errors={summary['format_errors']} · condition_mismatches={summary['condition_mismatches']}", flush=True)
    if substitution:
        comparison = summary["reference_substitution"]
        print(f"paired={comparison['paired']} · recovered={comparison['recovered']} · "
              f"regressed={comparison['regressed']} · change_pp={comparison['difference_percentage_points']}", flush=True)
        print(f"COMPARISON {Path(result['folder']) / 'substitution_comparison.json'}", flush=True)
    if options.task == "e2e":
        label, filename = "REPORT", "report.html"
    else:
        label, filename = "SUMMARY", "summary.json"
    print(f"{label} {Path(result['folder']) / filename}", flush=True)
    return 130 if stop.is_set() else 0


if __name__ == "__main__":
    raise SystemExit(main())
