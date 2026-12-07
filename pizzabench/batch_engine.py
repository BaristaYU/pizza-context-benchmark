"""Batch model runs with resume, attempt history and reports.

Ported from main's shared batch engine. The run identity, resume validation and
immutable attempt history (``batch.py``), the summary and HTML report
(``batch_report.py``) and the 429 stop behaviour are the same. This version drives the
coordinate kitchen through ``ai_runner.run_agent`` and adds a total cost budget.
"""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from threading import Event

from . import ai_runner, computer_use, dataset_record, reference_substitution, staged_e2e
from .batch import dataset_fingerprint, prepare_run, run_reproducibility, store_attempt, write_json
from .batch_report import render_html, summarize
from .controls import STRUCTURED_TASKS, TASK_NAMES, build_controls, initial_event
from .kitchen import VERSION as KITCHEN_VERSION
from .providers import REQUEST_TIMEOUT, RequestPacer, create_session


RESOURCE_LIMITS = {"time_limit", "request_limit", "tool_limit", "cost_limit"}
RETRYABLE = {"api_error", "not_run", "cancelled", "environment_error"} | RESOURCE_LIMITS


def resume_policy(official):
    return {"case_resource_limits": "preserve" if official else "retry",
            "retried_terminations": sorted(RETRYABLE - RESOURCE_LIMITS if official else RETRYABLE),
            "batch_budget_cost_limit": "retry"}


def retried_on_resume(report, official):
    if official and report["termination"] in RESOURCE_LIMITS:
        return report.get("cost_limit_scope") == "batch"
    return report["termination"] in RETRYABLE


def preflight_cases(cases, *, task="e2e", **environment_options):
    """Every case must open in the kitchen before any model request is sent."""
    failures, events = [], []
    for case in cases:
        try:
            events.append(initial_event(case, task, environment_options))
        except Exception as exc:
            failures.append(f"{case.get('id')}: {exc}")
    if failures:
        raise ValueError("주방에서 열 수 없는 문항이 있습니다: " + "; ".join(failures[:5]))
    return events


def run_batch(cases, provider, model, key, folder, *, resume=False, request_interval=3, max_requests=60,
              max_tools=150, max_seconds=900, max_consecutive_errors=5, max_cost_usd=None,
              max_total_cost_usd=None, rules=None, session_options=None,
              environment_options=None, stop=None, on_event=None, session_factory=create_session,
              agent_runner=ai_runner.run_agent, config=None, task="e2e", nlu_stage="initial", substitution=None,
              repeat_index=None, repeat_count=None, data_record=None):
    ai_runner.validate_cost_limit(max_cost_usd, name="문항별 비용 한도")
    ai_runner.validate_cost_limit(max_total_cost_usd, name="배치 비용 한도")
    data_record = dataset_record.run_record(cases) if data_record is None else data_record
    if data_record["selection_fingerprint"] != dataset_fingerprint(cases):
        raise ValueError("데이터 기록과 실행할 문항이 다릅니다.")
    if (substitution is not None and data_record["official"]
            and not (substitution["manifest"].get("data") or {}).get("official")):
        raise ValueError("공식 정답 대체 실험에는 공식 기준 실행이 필요합니다.")
    initial_events = None
    environment_options = environment_options or {}
    session_options = session_options or {}
    config = config or ai_runner.load_config()
    stage = STRUCTURED_TASKS.get(task)
    staged = task == "staged-e2e"
    if substitution is not None and not staged:
        raise ValueError("Reference substitution requires Staged E2E")
    uses_model = reference_substitution.uses_model(substitution)
    baseline_reproducibility = substitution["manifest"].get("reproducibility", {}) if substitution else {}
    if substitution:
        baseline_seed = (baseline_reproducibility.get("sampling_seed") or {}).get("requested")
        if session_options.get("seed") is None and baseline_seed is not None:
            session_options = {**session_options, "seed": baseline_seed}
        elif not uses_model and session_options.get("seed") != baseline_seed:
            raise ValueError("정답 대체 실험에는 기준 실행과 같은 seed가 필요합니다.")
    stage_options = {"stage": nlu_stage} if task == "nlu" else {}
    if stage or staged:
        if rules is not None or environment_options:
            raise ValueError(f"{TASK_NAMES[task]} uses a fixed evaluation prompt.")
        if staged:
            staged_e2e.preflight_cases(cases, nlu_stage=nlu_stage)
        else:
            stage.preflight_cases(cases, **stage_options)
        session_options = {**session_options, "timeout": min(session_options.get("timeout", REQUEST_TIMEOUT), max_seconds)}
    elif task in {"e2e", "tool-use"}:
        if task == "tool-use" and rules is not None:
            raise ValueError("Tool Use uses the reference plan and the tool definitions.")
        initial_events = preflight_cases(cases, task=task, **environment_options)
    elif task == "computer-use":
        if rules is not None or environment_options:
            raise ValueError("Computer Use uses the fixed kitchen viewport and production plan.")
        computer_use.window_grabber()
        computer_use.preflight_cases(cases)
    else:
        raise ValueError(f"Unsupported batch task: {task}")
    if uses_model and not key and provider != "vllm":
        raise ValueError("선택 서비스의 API 키를 설정하세요.")
    if (uses_model and (max_cost_usd is not None or max_total_cost_usd is not None)
            and not ai_runner.model_price(provider, model, config)):
        raise ValueError(f"{model}의 단가가 configs/agent_models.json에 없어 비용 한도를 적용할 수 없습니다.")
    folder = Path(folder)
    stop = stop or Event()
    pacer = RequestPacer(request_interval)
    if task == "planning":
        stage_options.update(max_tools=max_tools, max_seconds=max_seconds, request_delay=pacer.delay)

    def open_session(*, timeout=None):
        options = session_options if timeout is None else {
            **session_options, "timeout": min(session_options["timeout"], timeout)}
        return session_factory(provider, key, model, pacer=pacer, stop=stop, **options)

    if uses_model:
        probe = open_session()
        try:
            settings = dict(getattr(probe, "settings", {}))
        finally:
            probe.close()
    else:
        service = substitution["manifest"]["controls"]["service"]
        settings = {**service["generation_settings"], **service["operational_settings"], "provider": service["provider"]}
    reproducibility = run_reproducibility(
        settings,
        repeat_index=baseline_reproducibility.get("repeat_index", 1) if repeat_index is None else repeat_index,
        repeat_count=baseline_reproducibility.get("repeat_count", 1) if repeat_count is None else repeat_count,
    )
    if baseline_reproducibility and reproducibility != baseline_reproducibility:
        raise ValueError("정답 대체 실험에는 기준 실행과 같은 실험 회차, 반복 횟수, seed 설정이 필요합니다.")
    controls = build_controls(cases, settings, rules=rules, request_interval=request_interval,
                              max_requests=max_requests, max_tools=max_tools, max_seconds=max_seconds,
                              max_consecutive_errors=max_consecutive_errors, max_cost_usd=max_cost_usd,
                              task=task, nlu_stage=nlu_stage, environment_options=environment_options,
                              initial_events=initial_events)
    if substitution is not None:
        controls = reference_substitution.apply_controls(controls, substitution)
    manifest, reports = prepare_run(folder, cases, provider, model, resume, controls=controls,
                                    reproducibility=reproducibility, data=data_record,
                                    resume_policy=resume_policy(data_record["official"]))
    recovery = None
    restart_policy = "same_input" if stage else "initial_state"
    state_path = folder / "batch_state.json"
    if resume and state_path.exists():
        old_state = json.loads(state_path.read_text(encoding="utf-8"))
        if old_state.get("status") == "running":
            recovery = {"previous_active_case_id": old_state.get("active_case_id"), "restart_policy": restart_policy,
                        "usage_note": "강제 종료 직전 요청의 사용량은 응답을 받지 못했으면 미확인입니다."}
            archive = {"state": old_state, "recovery": recovery}
            snapshot_path = folder / "active_case_snapshot.json"
            if snapshot_path.exists():
                archive["snapshot"] = json.loads(snapshot_path.read_text(encoding="utf-8"))
            target = folder / "history" / "recovery" / ("exit_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".json")
            target.parent.mkdir(parents=True, exist_ok=True)
            write_json(target, archive)
    if resume and (folder / "summary.json").exists():
        backup = folder / "history" / "summaries" / ("summary_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".json")
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes((folder / "summary.json").read_bytes())

    def sanitized(value):
        text = json.dumps(value, ensure_ascii=False)
        return json.loads(text.replace(key, "[REDACTED]") if key else text)

    def emit(event):
        if on_event:
            on_event(sanitized(event))

    batch_stop = None
    operational_warnings = []
    spent = 0.0

    def journal(status, active_case_id=None):
        write_json(state_path, {"status": status, "active_case_id": active_case_id,
                                "updated_at": datetime.now().astimezone().isoformat(),
                                "restart_policy": restart_policy})

    def persist():
        summary = summarize(cases, reports, model, task=TASK_NAMES[task])
        policy = "Observation only; prompts, tools, kitchen, grading and API parameters are unchanged."
        if substitution:
            policy = "Reuse the baseline prefix, replace one output and generate the remaining stages."
        elif staged:
            policy = "One response per generation stage, then local plan replay."
        elif stage:
            policy = "One response per case."
        summary.update(provider=provider, dataset_fingerprint=manifest["dataset_fingerprint"],
                       control_fingerprint=manifest["control_fingerprint"],
                       service_fingerprint=manifest.get("service_fingerprint"), controls=manifest["controls"],
                       reproducibility=manifest["reproducibility"], data=manifest.get("data"),
                       resume_policy=manifest.get("resume_policy"),
                       run_manifest=manifest, batch_stop_reason=batch_stop, recovery=recovery,
                       operational_warnings=operational_warnings,
                       batch_cost_limit_usd=max_total_cost_usd, batch_spent_usd=round(spent, 6),
                       usage_measurement={"policy": policy,
                                          "request_counts": "Request attempts reported by the runner; usage only when returned by the provider."})
        for field in ("input_stage", "scoring_version", "reference_stage"):
            if field in controls:
                summary[field] = controls[field]
        if task in {"e2e", "tool-use", "planning", "computer-use", "staged-e2e"}:
            summary["environment"] = KITCHEN_VERSION
        if substitution is not None:
            comparison = reference_substitution.compare(substitution, reports)
            summary["reference_substitution"] = {key: value for key, value in comparison.items() if key != "rows"}
            write_json(folder / "substitution_comparison.json", comparison)
        write_json(folder / "summary.json", summary)
        if task == "e2e":
            (folder / "report.html").write_text(render_html(summary), encoding="utf-8")
        return summary

    summary = persist()
    journal("running")
    emit({"kind": "batch_ready", "folder": str(folder), "summary": summary})
    display = None
    try:
        for index, case in enumerate(cases):
            if stop.is_set():
                batch_stop = "cancelled"
                break
            previous = reports[index]
            if not retried_on_resume(previous, data_record["official"]):
                emit({"kind": "batch_progress", "index": index + 1, "total": len(cases), "case_id": case["id"],
                      "preserved": True, "report": previous, "summary": summary})
                continue
            case_limit = max_cost_usd
            if uses_model and max_total_cost_usd is not None:
                remaining = max_total_cost_usd - spent
                if remaining <= 0:
                    batch_stop = "cost_limit"
                    break
                case_limit = remaining if case_limit is None else min(case_limit, remaining)
            journal("running", case["id"])
            write_json(folder / "active_case_snapshot.json",
                       {"case_id": case["id"], "status": "starting", "request_usage": "not yet observed"})

            def checkpoint(event, case_id=case["id"]):
                snapshot = sanitized({"case_id": case_id, "status": "in_progress",
                                      "updated_at": datetime.now().astimezone().isoformat(),
                                      "requests": event.get("requests"), "records": event.get("records", []),
                                      **({"stages": event["stages"]} if "stages" in event else {})})
                try:
                    write_json(folder / "active_case_snapshot.json", snapshot)
                except OSError:
                    operational_warnings.append("진행 기록을 저장하지 못해 후속 실행을 중지했습니다.")
                    stop.set()
                emit({"kind": "batch_case_progress", "case_id": case_id, "requests": event.get("requests")})

            emit({"kind": "batch_case_start", "case_id": case["id"], "index": index + 1, "total": len(cases)})
            session = None
            try:
                if staged:
                    pair = substitution["pairs"][case["id"]] if substitution else None
                    report = staged_e2e.run_case(case, provider, model, open_session, nlu_stage=nlu_stage,
                                                 stop=stop, config=config, request_delay=pacer.delay,
                                                 max_requests=max_requests, max_tools=max_tools, max_seconds=max_seconds,
                                                 max_cost_usd=case_limit, on_event=checkpoint, substitution=pair)
                elif stage:
                    session = open_session()
                    report = stage.run_case(case, session, stop=stop, max_cost_usd=case_limit,
                                            config=config, **stage_options)
                else:
                    session = open_session()
                    options = dict(environment_options)
                    if task == "tool-use":
                        options["reference_plan"] = case["tool_calling"]
                    if task == "computer-use":
                        if display is None:
                            display = computer_use.ScreenDisplay()
                        options["display"] = display
                    runner = computer_use.run_case if task == "computer-use" else agent_runner
                    report = runner(case, session, stop=stop, rules=rules,
                                    max_requests=max_requests, max_tools=max_tools, max_seconds=max_seconds,
                                    max_consecutive_errors=max_consecutive_errors, max_cost_usd=case_limit,
                                    on_event=checkpoint, config=config, **options)
            except KeyboardInterrupt:
                stop.set()
                batch_stop = "cancelled"
                break
            except ai_runner.ObservationError as exc:
                report = {"case_id": case["id"], "model": model, "termination": "environment_error",
                          "requests": 0, "error": str(exc)}
            except Exception as exc:
                code = getattr(exc, "code", None)
                report = {"case_id": case["id"], "model": model,
                          "termination": "cancelled" if stop.is_set() else "api_error", "requests": 0,
                          "error": None if stop.is_set() else ai_runner.safe_error(exc),
                          "error_code": code if isinstance(code, int) and not stop.is_set() else None}
            finally:
                if session:
                    session.close()
            report["provider"] = provider
            if report["termination"] == "cost_limit":
                reached = (max_cost_usd is not None
                           and ((report.get("cost") or {}).get("total_usd") or 0) >= max_cost_usd)
                report["cost_limit_scope"] = "batch" if case_limit != max_cost_usd and not reached else "case"
            if task != "e2e":
                report.setdefault("task", TASK_NAMES[task])
                for field in ("input_stage", "scoring_version", "reference_stage"):
                    if field in controls:
                        report.setdefault(field, controls[field])
            spent += (report.get("cost") or {}).get("total_usd") or 0
            write_json(folder / "active_case_snapshot.json",
                       sanitized({"case_id": case["id"], "status": "result_received", "report": report}))
            reports[index] = store_attempt(folder, sanitized(report), previous)
            journal("running")
            if report.get("error_code") == 429:
                batch_stop = "quota"
            elif report["termination"] == "environment_error":
                batch_stop = "environment_error"
            elif stop.is_set():
                batch_stop = "cancelled"
            elif uses_model and max_total_cost_usd is not None and spent >= max_total_cost_usd:
                batch_stop = "cost_limit"
            summary = persist()
            emit({"kind": "batch_progress", "index": index + 1, "total": len(cases), "case_id": case["id"],
                  "preserved": False, "report": reports[index], "summary": summary})
            if batch_stop:
                break
    finally:
        if display is not None:
            display.close()
    journal(batch_stop or "finished")
    summary = persist()
    result = {"folder": str(folder), "summary": summary, "reports": deepcopy(reports)}
    emit({"kind": "batch_done", **result})
    return result
