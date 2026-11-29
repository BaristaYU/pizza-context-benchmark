import json
from pathlib import Path

from .batch import dataset_fingerprint
from .controls import source_digest
from .data_io import read_json, read_jsonl
from .english100 import derived_files, review_approved


DATASET_FILE = "benchmark_cases.jsonl"
REVIEWED = ("linguistics", "answer")
OFFICIAL_FIELDS = ("question", "answer", "review", "state")


def case_approval(case):
    if not isinstance(case.get("review"), dict):
        return {field: "unknown" for field in REVIEWED}
    return {field: "approved" if review_approved(case, field) else "draft" for field in REVIEWED}


def selection_record(cases):
    approvals = [{"id": case["id"], **case_approval(case)} for case in cases]
    statuses = [approval[field] for approval in approvals for field in REVIEWED]
    if statuses and all(status == "approved" for status in statuses):
        review_status = "approved"
    elif "approved" in statuses:
        review_status = "partial"
    else:
        review_status = "draft" if "draft" in statuses else "unknown"
    return {"cases": len(cases), "review_status": review_status,
            "linguistics_approved": sum(item["linguistics"] == "approved" for item in approvals),
            "answer_approved": sum(item["answer"] == "approved" for item in approvals),
            "both_approved": sum(item["linguistics"] == item["answer"] == "approved" for item in approvals),
            "approvals": approvals}


def dataset_info(source):
    info = {"file": None, "sha256": None, "version": None, "review_status": None}
    path = None if source is None else Path(source)
    if path is None or not path.is_file():
        return info
    info.update(file=path.name, sha256=source_digest(path))
    manifest = path.with_name("manifest.json")
    if path.name == DATASET_FILE and manifest.is_file():
        try:
            value = read_json(manifest)
        except ValueError:
            return info
        if isinstance(value, dict):
            info.update(version=value.get("dataset_version"), review_status=value.get("review_status"))
    return info


def same_content(path, value):
    if not path.is_file():
        return False
    try:
        stored = (read_jsonl if path.suffix == ".jsonl" else read_json)(path)
    except ValueError:
        return False
    return json.dumps(stored, sort_keys=True) == json.dumps(value, sort_keys=True)


def check_official(cases, source):
    path = None if source is None else Path(source)
    if path is None or path.name != DATASET_FILE or not path.is_file():
        raise ValueError(f"공식 실행에는 파생 파일과 함께 생성한 {DATASET_FILE}가 필요합니다.")
    rows = read_jsonl(path)
    by_id = {row.get("id"): row for row in rows}
    unapproved = []
    for case in cases:
        row = by_id.get(case["id"])
        if (row is None or any(field not in case for field in OFFICIAL_FIELDS)
                or any(row.get(key) != value for key, value in case.items() if key != "label")):
            raise ValueError(f"{case['id']}: 선택한 문항이 공식 데이터 파일의 문항과 다릅니다.")
        pending = [field for field, status in case_approval(row).items() if status != "approved"]
        if pending:
            unapproved.append(f"{case['id']}({', '.join(pending)})")
    if unapproved:
        listed = ", ".join(unapproved[:10]) + (f" 외 {len(unapproved) - 10}문항" if len(unapproved) > 10 else "")
        raise ValueError(f"공식 실행에는 선택한 모든 문항의 L과 A 승인이 필요합니다. 미승인: {listed}")
    try:
        generated = derived_files(rows, keep_edited="all")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"공식 데이터를 다시 생성할 수 없습니다: {exc}") from exc
    stale = [name for name, value in generated.items() if not same_content(path.parent / name, value)]
    if stale:
        raise ValueError("저장된 데이터가 다시 생성한 결과와 다릅니다: " + ", ".join(stale)
                         + ". python -m pizzabench.english100으로 갱신하고 결과를 확인하세요.")


def run_record(cases, source=None, *, official=False):
    if official:
        check_official(cases, source)
    return {"official": official, "consistency": "regenerated" if official else "not_checked",
            "dataset": dataset_info(source), "selection": selection_record(cases),
            "selection_fingerprint": dataset_fingerprint(cases)}
