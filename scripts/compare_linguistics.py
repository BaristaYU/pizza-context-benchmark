"""Compare the assistant's L draft with the annotators' order forms.

    python scripts/compare_linguistics.py data/english100/l_annotations/L_결과_*.json --output ../pizza-benchmark-results/l_review.md

The annotators split the 100 cases, so each case is compared once: draft against the
annotator who answered it. The report gives exact agreement per stage, the options that
differ most, every differing case with its options, so the team can settle the ground
truth, and the understanding-difficulty labels before and after the clarification.
"""

import argparse
import ast
from collections import Counter
import json
from pathlib import Path
import re
import sys
import zipfile

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from pizzabench.data_io import read_jsonl
from pizzabench.linguistics_form import STAGES, compare, order_fingerprint, ticked

DATA = REPO / "data" / "english100" / "benchmark_cases.jsonl"
LEVELS = ("하", "중", "상")
EXCLUSIONS = {"unconfirmed": "같은 주문의 답인지 확인할 수 없는 이전 버전 답",
              "other_order": "교체·변경된 주문이거나 데이터에 없는 문항의 답"}


def load_draft(path=DATA):
    forms, texts = {}, {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            case = json.loads(line)
            texts[case["id"]] = case["question"]["order_text"]
            for stage in STAGES:
                forms[(case["id"], stage)] = case["linguistics"][stage]
    return forms, texts


def current_fingerprints(path=DATA):
    return {case["id"]: order_fingerprint(case["question"]["order_text"], case["question"].get("clarification_text"))
            for case in read_jsonl(path)}


def bundle_questions(path):
    path = Path(path)
    if path.is_dir():
        path = path / "L_annotator.pyw"
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = [name for name in archive.namelist() if name.endswith(".pyw")]
            if len(names) != 1:
                raise ValueError(f"{path}: 배포 압축에는 .pyw 파일이 하나 있어야 합니다.")
            source = archive.read(names[0]).decode("utf-8-sig")
    else:
        source = path.read_text(encoding="utf-8-sig")
    for node in ast.parse(source).body:
        if (isinstance(node, ast.Assign) and any(getattr(target, "id", None) == "EMBEDDED" for target in node.targets)
                and isinstance(node.value, ast.Call) and len(node.value.args) == 1
                and isinstance(node.value.args[0], ast.Constant)):
            return json.loads(node.value.args[0].value)["questions"]
    raise ValueError(f"{path}: 배포한 작성 도구의 문항을 찾지 못했습니다.")


def legacy_fingerprints(path):
    questions = bundle_questions(path)
    if any("order_fingerprint" in question for question in questions):
        raise ValueError("--legacy-bundle에는 주문 식별값이 없던 이전 배포본을 지정하세요. "
                         "지정한 파일은 식별값을 저장하는 새 버전입니다.")
    return {question["id"]: order_fingerprint(question["order_text"], question.get("clarification_text"))
            for question in questions}


def load_annotations(path):
    """Finished answers from a tool result file. Drafts are work in progress and are left out."""
    value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return value.get("annotator") or Path(path).stem, value["answers"]


def match_orders(answers, current, legacy=None):
    matched, excluded = {}, {}
    for case_id, answer in answers.items():
        fingerprint = answer.get("order_fingerprint") or (legacy or {}).get(case_id)
        if fingerprint is None:
            excluded[case_id] = "unconfirmed"
        elif current.get(case_id) != fingerprint:
            excluded[case_id] = "other_order"
        else:
            matched[case_id] = answer
    return matched, excluded


def forms_and_labels(path, answers):
    forms, difficulty = {}, {}
    for case_id, answer in answers.items():
        labels = answer.get("difficulty") or {}
        for stage in STAGES:
            forms[(case_id, stage)] = answer[stage]
            label = labels.get(stage) or None
            if label is not None and label not in LEVELS:
                raise ValueError(f"{path}: {case_id} {stage}의 난이도 {label!r}는 하, 중, 상이 아닙니다.")
            difficulty[(case_id, stage)] = label
    return forms, difficulty


def option_of(difference):
    """'pizza 1 side 2: olive expected True, got False' -> 'olive'."""
    match = re.search(r"([a-z_0-9]+):? expected", difference)
    return match.group(1) if match else difference


def pair(name_a, forms_a, name_b, forms_b):
    shared = sorted(set(forms_a) & set(forms_b))
    rows, options = [], Counter()
    for key in shared:
        result = compare(forms_a[key], forms_b[key])
        if not result["passed"]:
            rows.append((key, result))
            options.update(option_of(difference) for difference in result["differences"])
    by_stage = {stage: [k for k in shared if k[1] == stage] for stage in STAGES}
    return {"a": name_a, "b": name_b, "shared": len(shared), "disagreements": rows, "options": options,
            "agreement": {stage: (len(keys) - sum(1 for k, _ in rows if k[1] == stage), len(keys))
                          for stage, keys in by_stage.items()}}


def render(results, draft, texts):
    lines = ["# L 주문서 일치도", ""]
    for result in results:
        lines.append(f"## {result['a']} 대 {result['b']}")
        lines.append("")
        for stage, (same, total) in result["agreement"].items():
            rate = f"{same / total * 100:.1f}%" if total else "비교할 답 없음"
            lines.append(f"- {stage}: {same} / {total} 일치 ({rate})")
        if result["options"]:
            lines.append("- 가장 자주 갈린 선택지: " + ", ".join(f"{k} {v}회" for k, v in result["options"].most_common(10)))
        lines.append("")
        for (case_id, stage), outcome in result["disagreements"]:
            lines.append(f"### {case_id} · {stage}")
            lines.append(f"주문: {texts.get(case_id, '')}")
            lines.append("")
            if outcome.get("form_error"):
                lines.append(f"- 형식 오류: {outcome['form_error']}")
            lines += [f"- {difference}" for difference in outcome["differences"]]
            lines.append(f"- {result['a']}: " + "; ".join(ticked(draft[result['a']][(case_id, stage)])))
            lines.append("")
    return "\n".join(lines)


def label_values(difficulties):
    found = {}
    for name, labels in difficulties.items():
        for key, value in labels.items():
            if value:
                found.setdefault(key, {})[name] = value
    return found


def merged_labels(difficulties):
    return {key: next(iter(values.values())) for key, values in label_values(difficulties).items()
            if len(set(values.values())) == 1}


def label_conflicts(difficulties):
    return {key: values for key, values in label_values(difficulties).items() if len(set(values.values())) > 1}


def attention_lines(excluded, conflicts):
    lines = []
    for name, cases in excluded.items():
        for reason, title in EXCLUSIONS.items():
            ids = sorted(case_id for case_id, found in cases.items() if found == reason)
            if ids:
                lines.append(f"- 제외 · {name} · {title}: {', '.join(ids)}")
    for (case_id, stage), values in sorted(conflicts.items()):
        listed = ", ".join(f"{name} {value}" for name, value in values.items())
        lines.append(f"- 난이도 충돌(저장하지 않음) · {case_id} · {stage}: {listed}")
    return lines


def write_difficulty(difficulties, data_path=DATA):
    """Store the difficulty labels and rebuild the English 100 derivatives when applicable."""
    from pizzabench.data_io import write_jsonl
    from pizzabench.english100 import rebuild
    data_path = Path(data_path)
    labels = merged_labels(difficulties)
    rows = read_jsonl(data_path)
    for row in rows:
        lcs = row["question"]["difficulty"].setdefault("lcs", {"initial": None, "clarified": None})
        for stage in STAGES:
            if (row["id"], stage) in labels:
                lcs[stage] = labels[(row["id"], stage)]
    if data_path.name == DATA.name:
        rebuild(data_path.parent, authored=rows, keep_edited="all")
    else:
        write_jsonl(data_path, rows)
    return sum(bool(r["question"]["difficulty"]["lcs"]["initial"]) for r in rows)


def render_balance(labels, data_path=DATA):
    """Structure tier against first-utterance understanding, to see which cells need rebalancing."""
    tiers = {}
    for line in Path(data_path).read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            case = json.loads(line)
            tiers[case["id"]] = case["question"]["difficulty"]["ocs"]
    cells = Counter((tiers[c], labels[(c, "initial")]) for c, s in labels if s == "initial" and c in tiers)
    lines = ["", "## 구조 난이도 대 이해 난이도(① 첫 말)", "",
             "| 구조 \\ 이해 | " + " | ".join(LEVELS) + " | 합 |", "| --- |" + " --- |" * (len(LEVELS) + 1)]
    for tier in LEVELS:
        row = [cells.get((tier, level), 0) for level in LEVELS]
        lines.append(f"| {tier} | " + " | ".join(map(str, row)) + f" | {sum(row)} |")
    totals = [sum(cells.get((tier, level), 0) for tier in LEVELS) for level in LEVELS]
    lines.append("| 합 | " + " | ".join(map(str, totals)) + f" | {sum(totals)} |")
    return "\n".join(lines)


def render_difficulty(difficulties):
    """Label counts per stage, and how labels move from the first utterance to after the clarification."""
    labels = merged_labels(difficulties)
    cases = sorted({case_id for case_id, _ in labels})
    lines = ["# 이해 난이도 라벨", ""]
    for stage, title in (("initial", "① 첫 말"), ("clarified", "② 다시 들은 뒤")):
        counts = Counter(label for (_, label_stage), label in labels.items() if label_stage == stage)
        lines.append(f"- {title}: " + ", ".join(f"{level} {counts.get(level, 0)}개" for level in LEVELS))
    moves = Counter((labels[(c, "initial")], labels[(c, "clarified")]) for c in cases
                    if (c, "initial") in labels and (c, "clarified") in labels)
    lines += ["", "| ① \\ ② | " + " | ".join(LEVELS) + " |", "| --- |" + " --- |" * len(LEVELS)]
    for before in LEVELS:
        lines.append(f"| {before} | " + " | ".join(str(moves.get((before, after), 0)) for after in LEVELS) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("annotations", nargs="+", type=Path, help="Result files from the annotation tool")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--output", type=Path, help="Markdown report path")
    parser.add_argument("--write-difficulty", action="store_true",
                        help="Store the understanding-difficulty labels in the data and rebuild it")
    parser.add_argument("--legacy-bundle", type=Path,
                        help="Distributed tool that wrote results without order fingerprints: .pyw, its folder or zip")
    options = parser.parse_args(argv)
    try:
        draft_forms, texts = load_draft(options.data)
        current = current_fingerprints(options.data)
        legacy = legacy_fingerprints(options.legacy_bundle) if options.legacy_bundle else None
        sources, difficulties, excluded = {"draft": draft_forms}, {}, {}
        for path in options.annotations:
            name, answers = load_annotations(path)
            label, number = name, 2
            while label in sources:
                label, number = f"{name} ({number})", number + 1
            matched, excluded[label] = match_orders(answers, current, legacy)
            sources[label], difficulties[label] = forms_and_labels(path, matched)
    except (OSError, KeyError, SyntaxError, ValueError, zipfile.BadZipFile) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    results = [pair("draft", draft_forms, name, forms) for name, forms in sources.items() if name != "draft"]
    conflicts = label_conflicts(difficulties)
    attention = attention_lines(excluded, conflicts)
    report = (render(results, sources, texts) + "\n" + render_difficulty(difficulties)
              + render_balance(merged_labels(difficulties), options.data))
    if attention:
        report = "\n".join(["# 확인이 필요한 항목과 제외한 답", "", *attention, "", report])
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(report + "\n", encoding="utf-8")
    for result in results:
        summary = ", ".join(f"{stage} {same}/{total}" for stage, (same, total) in result["agreement"].items())
        print(f"{result['a']} vs {result['b']}: {summary}")
    for line in attention:
        print(line)
    if options.write_difficulty:
        try:
            stored = write_difficulty(difficulties, options.data)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        print(f"Stored understanding difficulty for {stored} cases.")
    unconfirmed = any(reason == "unconfirmed" for cases in excluded.values() for reason in cases.values())
    if unconfirmed:
        print("이전 버전 답은 작성에 사용한 배포본을 --legacy-bundle로 지정해야 대조하고 저장합니다.")
    return 1 if unconfirmed or conflicts else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
