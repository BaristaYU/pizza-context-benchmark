"""Join recorded stage outcomes by case ID without running the model or scorer."""

from collections import Counter
from html import escape
import json
import os
from pathlib import Path
from urllib.parse import quote

from .batch import CASE_ID, locate_case_result
from .batch_report import case_passed
from .data_io import read_json


TASK_LABELS = {
    "e2e": "E2E", "order_execution": "E2E", "nlu": "NLU", "planning": "Planning", "reasoning": "Reasoning",
    "tool use": "Tool Use", "tool_use": "Tool Use", "computer use": "Computer Use", "computer_use": "Computer Use",
    "staged e2e": "Staged E2E", "staged-e2e": "Staged E2E",
}
STATUS_LABELS = {
    "passed": "통과", "format_error": "형식 오류", "condition_mismatch": "조건 불일치",
    "execution_error": "계획 실행 실패", "not_submitted": "제출 미완료", "plan_mismatch": "계획 이행 실패",
    "not_run": "미실행", "ineligible": "대체 조건 미충족", "api_error": "API 오류", "cancelled": "중지", "time_limit": "시간 한도",
    "request_limit": "요청 한도", "tool_limit": "조작 한도", "cost_limit": "비용 한도",
    "tool_error_limit": "반복 도구 오류", "environment_error": "실행 환경 오류", "incomplete": "미완료",
    "model_refusal": "모델 거절",
}


def _failed_actions(report):
    """The report may contain both UI/CLI events and their underlying kitchen trace."""
    calls = report.get("records") or report.get("interactions") or []
    errors = []
    for index, call in enumerate(calls, 1):
        response = call.get("response") or {}
        if response.get("ok") is False or response.get("error"):
            request = call.get("request") or call
            errors.append({"step": index, "tool": request.get("tool"), "args": request.get("args"),
                           "error": response.get("error"), "error_type": response.get("error_type")})
    return errors


def _case_entry(row, report, task, result_path):
    termination = report.get("termination") or row.get("termination")
    if not termination:
        termination = "finished" if report.get("finished") or report.get("status") == "COMPLETE" else "incomplete"
    score = report.get("score") or {}
    evaluation = report.get("evaluation") or {}
    outcome, plan = evaluation.get("outcome") or {}, evaluation.get("plan") or {}
    replay_failure = report.get("replay_failure")
    submitted = report.get("submitted", ((report.get("execution") or {}).get("final_state") or {}).get("submitted"))
    passed = (case_passed({**report, "termination": termination}, task) if report
              else row.get("passed") is True)
    if termination != "finished":
        status = termination
    elif passed:
        status = "passed"
    else:
        status = score.get("status") or row.get("grading_status")
        if status is None:
            if submitted is False:
                status = "not_submitted"
            elif plan.get("passed") is False and outcome.get("passed") is True:
                status = "plan_mismatch"
            else:
                status = "condition_mismatch"
    action_errors = _failed_actions(report)
    stop_reasons = [report.get("stop_reason"), *(turn.get("stop_reason") for turn in (report.get("turns") or []))]
    stop_reasons.extend(stage.get("stop_reason") for stage in (report.get("stages") or {}).values())
    return {"termination": termination, "status": status, "passed": passed,
            "failed_stage": report.get("failed_stage") or row.get("failed_stage"),
            "request_error": report.get("error") or row.get("error"),
            "http_status": report.get("error_code") or row.get("error_code"),
            "response_stop_reasons": dict(Counter(reason for reason in stop_reasons if isinstance(reason, str) and reason)),
            "grading_errors": score.get("errors") or row.get("grading_errors") or outcome.get("errors") or [],
            "condition_differences": score.get("differences") or None,
            "replay_failure": replay_failure, "submitted": submitted,
            "outcome": outcome or None, "plan": plan or None, "tool_errors": action_errors,
            "tool_error_count": len(action_errors) if report else row.get("tool_errors", 0),
            "record": str(result_path)}


def load_run(path):
    path = Path(path).resolve()
    if path.is_dir():
        path = path / "summary.json"
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a summary or case report: {path}")
    raw_task = value.get("task", "E2E")
    task = TASK_LABELS.get(str(raw_task).lower())
    if task is None:
        raise ValueError(f"Unknown task in {path}: {raw_task}")
    rows = value.get("rows")
    if rows is None and "case_id" in value:
        rows = [value]
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"No case records in {path}")

    entries = {}
    for row in rows:
        case_id = row["case_id"]
        if not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id) or case_id in entries:
            raise ValueError(f"Invalid or duplicate case ID in {path}: {case_id}")
        if row is value:
            record, result_path = value, path
        else:
            result_path = locate_case_result(path.parent, case_id)
            record = read_json(result_path) if result_path.is_file() and result_path != path else None
            if record and record.get("case_id") != case_id:
                raise ValueError(f"Case ID mismatch in {result_path}")
            if not record:
                result_path = path
        entries[case_id] = _case_entry(row, record or {}, task, result_path)
    metadata = {"source": str(path), "task": task, "input_stage": value.get("input_stage"),
                "reference_stage": value.get("reference_stage"),
                "provider": value.get("provider"), "model": value.get("model"),
                "scoring_version": value.get("scoring_version"),
                "dataset_fingerprint": value.get("dataset_fingerprint"),
                "control_fingerprint": value.get("control_fingerprint"), "data": value.get("data"),
                "counts": dict(Counter(entry["status"] for entry in entries.values()))}
    return metadata, entries


def build_report(paths):
    runs = [load_run(path) for path in paths]
    case_ids = sorted({case_id for _, entries in runs for case_id in entries})
    return {"version": 1, "runs": [metadata for metadata, _ in runs],
            "cases": [{"case_id": case_id, "results": [entries.get(case_id) for _, entries in runs]}
                      for case_id in case_ids]}


def _record_link(path, output_directory):
    try:
        return quote(os.path.relpath(path, output_directory).replace("\\", "/"), safe="/.-_")
    except ValueError:
        return Path(path).as_uri()


def render_html(report, output_directory):
    headers = []
    for run in report["runs"]:
        task = " · ".join(part for part in (run["task"], run["input_stage"]) if part)
        if run.get("reference_stage"):
            task += f" · {run['reference_stage'].upper()} 대체"
        model = " / ".join(str(part) for part in (run["provider"], run["model"]) if part)
        headers.append(f'<th scope="col">{escape(task)}<small>{escape(model)}</small></th>')
    rows = []
    evidence_fields = ("failed_stage", "request_error", "http_status", "response_stop_reasons", "grading_errors", "condition_differences",
                       "replay_failure", "submitted", "outcome", "plan", "tool_errors")
    for case in report["cases"]:
        cells = [f'<th scope="row">{escape(case["case_id"])}</th>']
        for result in case["results"]:
            if result is None:
                cells.append('<td class="missing">기록 없음</td>')
                continue
            label = STATUS_LABELS.get(result["status"], result["status"])
            color = "success" if result["passed"] else "missing" if result["status"] in {"not_run", "ineligible"} else "failure"
            evidence = {key: result[key] for key in evidence_fields if result.get(key) is not None and result[key] not in ([], {})}
            href = escape(_record_link(result["record"], output_directory), quote=True)
            detail = (f'<details><summary>근거</summary><pre>{escape(json.dumps(evidence, ensure_ascii=False, indent=2))}</pre></details>'
                      if evidence else "")
            errors = f'<small>도구 오류 {result["tool_error_count"]}회</small>' if result["tool_error_count"] else ""
            cells.append(f'<td><b class="{color}">{escape(label)}</b> {errors}{detail}<a href="{href}">원본</a></td>')
        rows.append('<tr>' + ''.join(cells) + '</tr>')
    return f"""<!doctype html>
<html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>PizzaBench 문항별 실패 분석</title>
<style>
body {{margin:32px;color:#202b36;background:#f6f8fa;font:15px/1.6 system-ui,sans-serif}}
table {{border-collapse:collapse;background:white;width:100%}}
th,td {{text-align:left;vertical-align:top;padding:10px 14px;border:1px solid #dce2e8;min-width:130px}}
thead th {{background:#edf2f7}} small {{display:block;color:#556476}}
.table {{overflow:auto}} .success {{color:#19633b}} .failure {{color:#98262f}} .missing {{color:#5c6775}}
pre {{font-size:12px;white-space:pre-wrap;max-width:36em;overflow-wrap:anywhere}} details {{margin:6px 0}}
</style>
<h1>문항별 실패 분석</h1>
<p>문항 ID로 {len(report["runs"])}개 실행을 연결했습니다. 각 열은 해당 실행에서 기록된 판정과 근거를 보여 줍니다.</p>
<div class="table"><table><thead><tr><th scope="col">문항</th>{''.join(headers)}</tr></thead>
<tbody>{''.join(rows)}</tbody></table></div></html>"""
