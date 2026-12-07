"""Trace stage-by-stage errors in a saved Staged E2E run without any model request.

python scripts/trace_staged_e2e.py --run RESULTS/staged_e2e_... --output RESULTS/trace_folder

Writes error_trace.json and error_trace.html to --output. The run folder is only read.
"""

import argparse
from html import escape
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from pizzabench import error_tracing
from pizzabench.batch import dataset_fingerprint, locate_case_result
from pizzabench.data_io import read_json, read_jsonl, write_json

DATA = REPO / "data" / "english100" / "benchmark_cases.jsonl"
STAGE_LABELS = {"nlu": "NLU (L)", "reasoning": "Reasoning (A)", "planning": "Planning (T)", "none": "불일치 없음"}
STATUS_LABELS = {
    "passed": "통과", "mismatch": "참조와 불일치", "equivalent_wording": "표기만 다름",
    "format_error": "형식 오류", "no_output": "출력 없음", "not_reached": "도달 안 함",
    "propagated": "앞 단계 오류 전파", "processing_error": "입력 처리 오류", "recovered": "회복",
    "information_gap": "최초 주문 정보 부족", "not_executable": "실행 불가", "not_submitted": "미제출",
}
TRANSITION_LABELS = {"nlu->reasoning": "NLU → Reasoning", "reasoning->planning": "Reasoning → Planning"}


def load_run(run, data):
    manifest = read_json(run / "run_manifest.json")
    controls = manifest.get("controls") or {}
    if controls.get("task") != "Staged E2E" or controls.get("reference_stage"):
        raise ValueError("A Staged E2E run without a reference substitution is required.")
    stage = controls.get("input_stage")
    if stage not in {"initial", "clarified"}:
        raise ValueError("The run does not record its NLU input condition.")
    by_id = {case["id"]: case for case in read_jsonl(data)}
    missing = [case_id for case_id in manifest["case_ids"] if case_id not in by_id]
    if missing:
        raise ValueError("Cases missing from the data: " + ", ".join(missing[:5]))
    cases = [by_id[case_id] for case_id in manifest["case_ids"]]
    if dataset_fingerprint(cases) != manifest.get("dataset_fingerprint"):
        raise ValueError("The data differs from the data this run was graded with.")
    records = [read_json(locate_case_result(run, case["id"])) for case in cases]
    return manifest, stage, cases, records


def _percent(item):
    return "—" if item["rate"] is None else f"{item['rate'] * 100:.0f}%"


def _bar_rows(rows, width=760, row=34, label_width=290):
    """Horizontal bars for (label, value, maximum, tooltip, series) rows."""
    height = row * len(rows) + 10
    plot = width - label_width - 90
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    for index, (label, value, maximum, tip, series, text) in enumerate(rows):
        y = index * row + 6
        length = 0 if not maximum else max(plot * value / maximum, 0)
        parts.append(f'<text x="{label_width - 10}" y="{y + 18}" text-anchor="end" class="axis">{escape(label)}</text>')
        parts.append(f'<g class="mark"><title>{escape(tip)}</title>'
                     f'<rect x="{label_width}" y="{y + 2}" width="{plot + 80}" height="{row - 8}" fill="transparent"/>'
                     f'<rect x="{label_width}" y="{y + 6}" width="{length:.1f}" height="{row - 16}" rx="4" '
                     f'fill="var(--series-{series})"/></g>')
        parts.append(f'<text x="{label_width + length + 8:.1f}" y="{y + 18}" class="value">{escape(text)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _stacked(rows, segments, width=760, row=64, label_width=290):
    """100% stacked bars; segments are (key, label, series)."""
    plot = width - label_width - 20
    height = row * len(rows) + 10
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    for index, (label, counts) in enumerate(rows):
        y = index * row + 6
        total = sum(counts.get(key, 0) for key, _, _ in segments)
        parts.append(f'<text x="{label_width - 10}" y="{y + 20}" text-anchor="end" class="axis">{escape(label)}</text>')
        parts.append(f'<text x="{label_width - 10}" y="{y + 36}" text-anchor="end" class="muted">n = {total}</text>')
        shown = " · ".join(f"{name} {counts[key]}" for key, name, _ in segments if counts.get(key))
        parts.append(f'<text x="{label_width}" y="{y + row - 4}" class="muted">{escape(shown)}</text>')
        x = label_width
        for key, name, series in segments:
            count = counts.get(key, 0)
            if not count or not total:
                continue
            span = plot * count / total
            parts.append(f'<g class="mark"><title>{escape(name)}: {count}건 ({count / total * 100:.0f}%)</title>'
                         f'<rect x="{x:.1f}" y="{y + 8}" width="{max(span - 2, 1):.1f}" height="{row - 34}" rx="4" '
                         f'fill="var(--series-{series})"/></g>')
            x += span
    parts.append("</svg>")
    used = {key for _, counts in rows for key, count in counts.items() if count}
    legend = "".join(f'<span><i style="background:var(--series-{series})"></i>{escape(name)}</span>'
                     for key, name, series in segments if key in used)
    return f'<div class="legend">{legend}</div>' + "".join(parts)


def render_html(result):
    summary, traces, source = result["summary"], result["cases"], result["source"]
    groups = summary["groups"]
    first = sorted(summary["first_mismatch"].items(), key=lambda item: -item[1])
    first_rows = []
    for key, count in first:
        stage, status = key.split(":", 1)
        label = STAGE_LABELS[stage] + ("" if stage == "none" else " · " + STATUS_LABELS.get(status, status))
        first_rows.append((label, count, summary["cases"], f"{label}: {count}건", 1 if stage == "none" else 2,
                           f"{count}건 ({count / summary['cases'] * 100:.0f}%)"))
    conditional = []
    for key, label in TRANSITION_LABELS.items():
        item = groups["all"][key]
        for name, field, series in (("직전 성공", "success_given_previous_success", 1),
                                    ("직전 실패", "success_given_previous_failure", 2)):
            value = item[field]
            text = f"{_percent(value)} ({value['count']}/{value['of']})"
            conditional.append((f"{label} · {name}", value["rate"] or 0, 1, f"{label}, {name}: {text}", series, text))
    segments = (("recovered_total", "회복 (참조 충족)", 1), ("propagated", "앞 단계 오류 전파", 2),
                ("information_gap", "최초 주문 정보 부족", 3), ("processing_error", "입력 처리 오류", 4),
                ("other", "실행 불가·미제출·출력 없음", 5))
    stacked_rows = []
    for key, label in TRANSITION_LABELS.items():
        status = groups["all"][key]["later_status_given_previous_failure"]
        counts = {"recovered_total": status.get("passed", 0) + status.get("recovered", 0)}
        for name in ("propagated", "information_gap", "processing_error"):
            counts[name] = status.get(name, 0)
        counts["other"] = sum(v for k, v in status.items() if k not in
                              {"passed", "recovered", "propagated", "information_gap", "processing_error"})
        stacked_rows.append((label, counts))

    def rate_table():
        head = ("<tr><th>집단</th><th>전이</th><th>직전 성공 → 성공</th><th>직전 실패 → 성공 (회복)</th>"
                "<th>직전 실패 → 실패 (전파)</th></tr>")
        body = []
        names = {"all": "전체", "without_information_gap": "정보 부족 제외", "information_gap": "정보 부족 문항"}
        for group, label in names.items():
            for key, item in groups[group].items():
                if key == "final":
                    continue
                cells = [f"{_percent(item[f])} ({item[f]['count']}/{item[f]['of']})"
                         for f in ("success_given_previous_success", "recovery", "propagation")]
                body.append(f"<tr><td>{label}</td><td>{escape(key)}</td>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
        return f"<table>{head}{''.join(body)}</table>"

    def case_table():
        rows = ["<tr><th>문항</th><th>정보 부족</th>" + "".join(f"<th>{STAGE_LABELS[s]}</th>" for s in error_tracing.STAGES)
                + "<th>최초 불일치</th><th>저장된 최종 판정</th></tr>"]
        for trace in traces:
            stages = "".join(f"<td>{STATUS_LABELS.get(trace['stages'][s]['status'], trace['stages'][s]['status'])}</td>"
                             for s in error_tracing.STAGES)
            first_stage = STAGE_LABELS[trace["first_mismatch"] or "none"]
            rows.append(f"<tr><td>{trace['case_id']}</td><td>{'예' if trace['information_gap'] else ''}</td>{stages}"
                        f"<td>{first_stage}</td><td>{'통과' if trace['stored_final']['passed'] else '실패'}</td></tr>")
        return f"<table>{''.join(rows)}</table>"

    final = groups["all"]["final"]
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Staged E2E 오류 추적</title>
<style>
:root{{color-scheme:light;--surface-1:#fcfcfb;--text-primary:#0b0b0b;--text-secondary:#52514e;--grid:#e4e2dc;
--series-1:#2a78d6;--series-2:#eb6834;--series-3:#1baf7a;--series-4:#eda100;--series-5:#e87ba4}}
@media (prefers-color-scheme:dark){{:root:where(:not([data-theme="light"])){{color-scheme:dark;--surface-1:#1a1a19;
--text-primary:#f0efec;--text-secondary:#c3c2b7;--grid:#3a3936;--series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;
--series-4:#c98500;--series-5:#d55181}}}}
:root[data-theme="dark"]{{color-scheme:dark;--surface-1:#1a1a19;--text-primary:#f0efec;--text-secondary:#c3c2b7;
--grid:#3a3936;--series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;--series-4:#c98500;--series-5:#d55181}}
body{{margin:0;background:var(--surface-1);color:var(--text-primary);font:15px/1.6 system-ui,"Malgun Gothic",sans-serif}}
main{{max-width:880px;margin:0 auto;padding:24px 16px 48px}}h1{{font-size:24px;margin:0 0 4px}}h2{{font-size:18px;margin:32px 0 8px}}
p,.muted{{color:var(--text-secondary)}}.chart{{width:100%;height:auto;display:block}}
.chart text{{font-size:13px;fill:var(--text-primary)}}.chart .muted{{fill:var(--text-secondary);font-size:12px}}
.chart .value{{fill:var(--text-secondary)}}.chart .inbar{{fill:#fff;font-weight:600}}.mark:hover rect+rect{{opacity:.8}}
.legend{{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13px;color:var(--text-secondary);margin:4px 0 8px}}
.legend i{{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px;vertical-align:-1px}}
table{{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}}th,td{{border-bottom:1px solid var(--grid);padding:6px 8px;text-align:left}}
.scroll{{overflow-x:auto}}details{{margin-top:12px}}
</style></head><body><main>
<h1>Staged E2E 단계별 오류 추적</h1>
<p>{escape(source['provider'])} · {escape(source['model'])} · NLU 입력 {escape(source['input_stage'])} · {summary['cases']}문항 · 최종 통과 {final['count']}/{final['of']}.
최종 판정은 저장된 점수와 {'모두 일치' if summary['final_consistent'] else '일부 불일치'}합니다. 최초 주문만으로 참조 A를 얻을 수 없는 정보 부족 문항은 {summary['information_gap']}건입니다.</p>
<h2>최초 불일치 단계</h2><p>각 문항에서 참조와 처음 어긋난 단계와 그 판정입니다.</p>{_bar_rows(first_rows)}
<h2>앞 단계 결과에 따른 다음 단계 성공률</h2>
<div class="legend"><span><i style="background:var(--series-1)"></i>직전 단계 성공</span><span><i style="background:var(--series-2)"></i>직전 단계 실패</span></div>
{_bar_rows(conditional)}
<h2>앞 단계가 틀렸을 때 다음 단계</h2><p>회복은 다음 단계가 참조를 충족한 경우, 전파는 틀린 입력을 그대로 처리한 경우, 입력 처리 오류는 입력과도 어긋난 경우입니다.</p>
{_stacked(stacked_rows, segments)}
<h2>조건부 성공률 표</h2><div class="scroll">{rate_table()}</div>
<details><summary>문항별 단계 판정</summary><div class="scroll">{case_table()}</div></details>
<p class="muted">{escape(error_tracing.TRACE_VERSION)} · 원본 {escape(source['run'])}</p>
</main></body></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", type=Path, required=True, help="Saved Staged E2E run folder")
    parser.add_argument("--output", type=Path, required=True, help="New folder for the trace and report")
    parser.add_argument("--data", type=Path, default=DATA)
    options = parser.parse_args(argv)
    try:
        run, output = options.run.resolve(), options.output.resolve()
        if output == run or run in output.parents:
            raise ValueError("Write the trace outside the run folder.")
        manifest, stage, cases, records = load_run(run, options.data)
        traces = [error_tracing.trace_case(case, record, nlu_stage=stage) for case, record in zip(cases, records)]
        result = {"source": {"run": str(run), "provider": manifest.get("provider"), "model": manifest.get("model"),
                             "input_stage": stage, "control_fingerprint": manifest.get("control_fingerprint"),
                             "dataset_fingerprint": manifest.get("dataset_fingerprint")},
                  "summary": error_tracing.summarize(traces), "cases": traces}
        output.mkdir(parents=True, exist_ok=True)
        write_json(output / "error_trace.json", result)
        (output / "error_trace.html").write_text(render_html(result), encoding="utf-8")
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"TRACE {output / 'error_trace.json'}")
    print(f"REPORT {output / 'error_trace.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
