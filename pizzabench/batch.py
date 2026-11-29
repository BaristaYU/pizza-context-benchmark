"""Run identities, conservative resume validation and immutable attempt history."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from time import sleep


def _results_root(repo):
    config = repo / "configs" / "results_dir.local.txt"
    if config.is_file():
        location = config.read_text(encoding="utf-8-sig").strip()
        if location:
            return (repo / Path(location).expanduser()).resolve()
    return repo.parent / "pizza-benchmark-results"


RESULTS_ROOT = _results_root(Path(__file__).resolve().parents[1])
CASE_ID = re.compile(r"[A-Za-z0-9_-]+")
RUN_FILE_STEMS = {"summary", "run_manifest", "batch_state", "active_case_snapshot", "substitution_comparison"}


def case_attempted(termination):
    return termination not in {"not_run", "ineligible"}


def validate_case_ids(ids):
    if (not ids or any(not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id) for case_id in ids)
            or len({case_id.casefold() for case_id in ids}) != len(ids)):
        raise ValueError("문항 ID는 안전한 파일 이름이어야 하며 대소문자를 무시해도 고유해야 합니다.")


def case_result_file(case_id):
    filename = f"{case_id}.json"
    return f"cases/{filename}" if case_id.casefold() in RUN_FILE_STEMS else filename


def locate_case_result(folder, case_id):
    """Find a case JSON, with a fallback for runs that used only the root directory."""
    path = folder / case_result_file(case_id)
    if path.parent != folder and not path.is_file():
        return folder / f"{case_id}.json"
    return path


def run_reproducibility(settings, *, repeat_index=1, repeat_count=1):
    if (type(repeat_index) is not int or type(repeat_count) is not int
            or not 1 <= repeat_index <= repeat_count):
        raise ValueError("실험 회차와 반복 횟수는 양의 정수이며 회차는 반복 횟수 이하여야 합니다.")
    seed = settings.get("sampling_seed") or {"requested": None, "value": None, "status": "unknown"}
    return {"repeat_index": repeat_index, "repeat_count": repeat_count, "sampling_seed": seed}


def dataset_fingerprint(cases):
    return hashlib.sha256(json.dumps(cases,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for delay in (0.02, 0.05, 0.1, 0.2):
        try:
            temporary.replace(path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in {5, 32, 33}:
                raise
            sleep(delay)
    temporary.replace(path)


def prepare_run(folder,cases,provider,model,resume=False,controls=None,*,reproducibility=None,data=None,resume_policy=None):
    folder=Path(folder)
    ids=[case['id'] for case in cases]
    validate_case_ids(ids)
    manifest={'version':1,'provider':provider,'model':model,'case_ids':ids,
              'dataset_fingerprint':dataset_fingerprint(cases),'created_at':datetime.now().astimezone().isoformat()}
    if reproducibility is not None:
        manifest["reproducibility"] = reproducibility
    if data is not None:
        manifest["data"] = data
    if resume_policy is not None:
        manifest["resume_policy"] = resume_policy
    if controls is not None:
        manifest['controls']=controls
        manifest['control_fingerprint']=controls['fingerprint']
        if controls.get('service_fingerprint'):manifest['service_fingerprint']=controls['service_fingerprint']
    if not resume:
        folder.mkdir(parents=True,exist_ok=False)
    elif not folder.is_dir(): raise ValueError('이어 실행할 결과 폴더가 없습니다.')
    reports=[]
    for case_id in ids:
        path = locate_case_result(folder, case_id) if resume else folder / case_result_file(case_id)
        reports.append(json.loads(path.read_text(encoding='utf-8')) if resume and path.exists() else
                       {'case_id':case_id,'model':model,'provider':provider,'termination':'not_run','requests':0})
    if resume:
        path=folder/'run_manifest.json'
        if path.exists():
            old=json.loads(path.read_text(encoding='utf-8'))
            if controls is not None and old.get('control_fingerprint')!=controls['fingerprint']:
                raise ValueError('통제변수 기록이 없거나 현재 설정과 다릅니다. 이전 결과는 보존하며 새 실험 폴더에서 실행하세요.')
            if controls is not None and old.get('service_fingerprint')!=controls.get('service_fingerprint'):
                raise ValueError('서비스 생성 설정이 이전 실행과 다릅니다. 이전 결과는 보존하며 새 실험 폴더에서 실행하세요.')
            if reproducibility is not None and old.get("reproducibility") != reproducibility:
                raise ValueError("이어 실행에는 기존 실험 회차와 반복 횟수, seed 설정이 필요합니다.")
            for name in ('provider','model','case_ids','dataset_fingerprint'):
                if old.get(name)!=manifest[name]: raise ValueError('이전 실행과 서비스·모델·문항 데이터가 다릅니다. 새 결과 폴더를 사용하세요.')
            if data is not None:
                recorded = old.get("data") or {}
                if bool(recorded.get("official")) != data["official"]:
                    raise ValueError('이전 실행과 공식 실행 여부가 다릅니다. 같은 --official 설정으로 이어 실행하거나 새 결과 폴더를 사용하세요.')
                if data["official"] and recorded.get("dataset") != data["dataset"]:
                    raise ValueError('공식 실행은 처음과 같은 데이터 버전으로만 이어 실행합니다. 새 결과 폴더를 사용하세요.')
            manifest=old
        else:
            if controls is not None:
                raise ValueError('이전 결과에는 통제변수 지문이 없습니다. 조건 동등성을 증명할 수 없어 자동 이어 실행하지 않습니다.')
            summary=json.loads((folder/'summary.json').read_text(encoding='utf-8'))
            old_provider=summary.get('provider') or str(summary.get('model_settings',{}).get('provider','gemini')).lower()
            if summary.get('model')!=model or old_provider!=provider or [r['case_id'] for r in summary['rows']]!=ids:
                raise ValueError('이전 결과의 서비스·모델·문항 ID가 다릅니다.')
            by_id={r['case_id']:r for r in summary['rows']}
            for case,report in zip(cases,reports):
                row=by_id[case['id']]
                if row.get('order_text')!=case['question'].get('order_text') or row.get('language')!=case['question'].get('language'):
                    raise ValueError('이전 문항의 주문·언어가 다릅니다.')
                if 'state' in report and report['state']!=case['state']: raise ValueError('이전 초기 상태가 다릅니다.')
            manifest['legacy_import_note']='Original run had no dataset hash. IDs, question text/language and recorded initial states matched. Original reference A hash cannot be proven retroactively; current complete data hash is enforced from this import onward.'
        for report,case in zip(reports,cases):
            if report.get('case_id')!=case['id'] or report.get('model')!=model:
                raise ValueError('문항 실행 결과의 ID 또는 모델이 다릅니다.')
    write_json(folder/'run_manifest.json',manifest)
    for report in reports:
        path = folder / case_result_file(report["case_id"])
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            write_json(path, report)
    return manifest,reports


def store_attempt(folder,new,previous):
    folder=Path(folder)
    history=deepcopy(previous.get('attempts',[]))
    if not history and case_attempted(previous.get('termination')):
        history=[{k:deepcopy(v) for k,v in previous.items() if k!='attempts'}]
    for index,attempt in enumerate(history,1):
        path=folder/'history'/new['case_id']/f'attempt_{index:04d}.json'
        path.parent.mkdir(parents=True,exist_ok=True)
        if not path.exists(): write_json(path,attempt)
    snapshot={k:deepcopy(v) for k,v in new.items() if k!='attempts'}
    new_history_path=None
    if case_attempted(new['termination']):
        history.append(snapshot)
        new_history_path=folder/'history'/new['case_id']/f'attempt_{len(history):04d}.json'
        new_history_path.parent.mkdir(parents=True,exist_ok=True)
        if new_history_path.exists():raise ValueError('실행 이력 파일이 이미 존재합니다. 덮어쓰지 않습니다.')
    value={**snapshot,'attempts':history}
    write_json(folder / case_result_file(new["case_id"]), value)
    if new_history_path is not None:write_json(new_history_path,snapshot)
    return value
