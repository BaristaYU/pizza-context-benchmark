# Staged E2E 실행 단계의 모델 직접 실행 · 구현 계획

상태: 계획. 코드는 아직 바꾸지 않았다. 2026-12-08 Codex 인계와 Claude Code의 읽기 전용 검토를 바탕으로 정리했다.

## 1. 배경과 문제

단계 연결형 E2E(Staged E2E)는 모델이 만든 L, A, T를 차례로 연결한다. 마지막 단계에서는 모델이 아니라 평가기가 생성 T를 로컬 주방에서 관측 없이 재생하고, 참조 A 충족과 제출 여부를 채점한다(`pizzabench/staged_e2e.py:120`, `pizzabench/planning.py:64` `assess_plan`).

그래서 현재 결과에는 두 가지 한계가 있다.

- `failed_stage = "execution"`은 생성 T가 틀렸다는 뜻이다. 모델이 실행에 실패했다는 뜻이 아니다. 재생 중 도구 오류는 `replay_failure`에, 나머지는 조건 불일치나 미제출로 기록된다.
- `--replace-stage t`는 모델을 호출하지 않는다(`reference_substitution.uses_model`). 대체되는 참조 T는 통과가 미리 검증된 계획이라(`reference_substitution._reference`), 기준 실행이 끝까지 간 문항은 모두 통과한다. 실행 단계의 영향을 재지 못한다.

독립 Tool Use는 참조 T를 받은 모델이 관측을 읽고 도구를 직접 호출하고, Direct E2E는 첫 주문부터 모델이 직접 호출한다. 세 평가는 계획과 입력이 서로 달라서, 기존 로그로는 문항 단위 대조만 할 수 있다. 같은 계획을 두고 로컬 재생과 모델 직접 실행을 짝지은 비교는 없다.

## 2. 목표

같은 문항, 같은 초기 S, 같은 생성 T를 고정하고 두 실행을 짝짓는다.

| 실행 | 수행자 | 기존 여부 |
| --- | --- | --- |
| 로컬 재생 | 평가기가 생성 T를 그대로 재생 | 기준 Staged E2E 결과에 이미 있음 |
| 모델 직접 실행 | 모델이 생성 T와 관측을 받아 도구를 호출 | 새로 실행 |

주 비교 기준은 **참조 A 충족과 제출**이다. 계획 이행, 관측·호출 오류, 중단 사유는 따로 보고한다.

연구 질문은 다음과 같다.

1. 맞는 계획이 주어졌을 때 모델이 직접 실행하면 얼마나 잃는가 (재생 통과 → 직접 실행 실패).
2. 틀린 계획을 모델이 그대로 따르는가, 관측을 보고 바로잡는가 (재생 실패 → 직접 실행 통과).

## 3. 재사용할 경로와 제약

**재사용할 수 있는 것**

- 실행기: `ai_runner.run_agent`와 `ToolEnvironment(reference_plan=...)`를 그대로 쓴다. 모델은 ready 이벤트(계획과 S의 관측)와 도구만 받고 Q·A는 받지 않는다.
- 초기 S: 재생과 직접 실행 모두 문항의 `state`로 `Kitchen.from_state`에서 시작한다.
- 기준 결과 읽기: `reference_substitution.load_baseline`과 같은 검사(같은 문항·순서·데이터, 같은 제공자·모델, 대체 없는 Staged E2E)를 재사용한다. 생성 T는 `stages.planning.normalized_answer`에 있다.
- 배치·재개·이력: `batch_engine.run_batch`의 Tool Use 경로. 배치는 `options["reference_plan"] = case["tool_calling"]`을 넘긴다.

**바꿔야 하는 제약**

- `ToolEnvironment.__init__`은 주어진 계획을 재생해 통과하지 못하면 거부한다(`pizzabench/game_cli.py:104`). 생성 T는 틀린 경우가 많아, 이대로는 재생 통과 문항만 실행된다. 연구 질문 2를 보려면 이 검사를 이 모드에서만 건너뛰어야 한다.
- 사전 점검도 같은 경로를 쓴다(`controls.initial_event` → `planning.reference_kitchen_plan`). 실패 계획이 하나라도 있으면 배치 전체가 "주방에서 열 수 없는 문항"으로 멈춘다.
- `reference_kitchen_plan`은 `Kitchen.ACTIONS`에 없는 도구(예: `observe`)를 거부한다. 생성 T에 이런 호출이 있으면 제외 사유를 기록하고 짝에서 뺀다.
- Tool Use의 `evaluation.passed`는 계획 이행까지 합친 값이다. 이 실험의 주 기준은 `score`(= `evaluation.outcome`)와 `termination == "finished"`다.

## 4. 설계

### 4-1. 실행 방법

`--replace-stage`처럼 기준 Staged E2E 실행을 받는 새 조건을 둔다.

```powershell
python scripts/run_benchmark.py --official --task staged-e2e --baseline <기준 Staged E2E 폴더> --execute-stage t --provider <같은 제공자> --model <같은 모델>
```

- `--execute-stage t`: 기준 실행의 생성 T를 모델이 직접 실행한다. 이름과 위치는 구현 때 확정한다. 별도 `--task`로 둘 수도 있다.
- 기준 실행과 같은 제공자, 모델, NLU 조건, 문항, 데이터를 요구한다.

### 4-2. 문항별 처리

| 기준 실행 상태 | 처리 |
| --- | --- |
| 생성 T 없음 (L·A·T 단계 중단, 형식 오류) | `ineligible` + 사유, 모델 호출 없음 |
| 생성 T에 주방 동작이 아닌 호출 포함 | `ineligible` + 사유 |
| 생성 T 있음 | 모델 직접 실행. 재생 결과와 짝지음 |

모델 직접 실행은 Tool Use와 같은 ready 이벤트, 도구, 한도를 쓴다. 계획 사전 통과 검사만 건너뛰고, 계획 이행은 생성 T를 기준으로 채점한다.

### 4-3. 기록

문항 JSON:

- `baseline`: 기준의 종료, 통과, `score.status`, `failed_stage`, `replay_failure`
- `plan_source`: `"baseline_generated_t"`와 생성 T의 해시
- 모델 실행 기록: `run_agent` 결과 전체 (`score`, `evaluation.plan`, `request_errors`, `protocol_errors`, `termination`, `error_code`)

배치 집계(`execution_comparison.json`):

| 짝 (재생 → 직접 실행) | 뜻 |
| --- | --- |
| 통과 → 통과 | 실행 손실 없음 |
| 통과 → 실패 | 실행 병목 |
| 실패 → 통과 | 모델이 관측으로 계획을 보정 |
| 실패 → 실패 | 계획 결함 유지 |
| 직접 실행 미완료 | 중단 사유별로 따로 셈 |

계획 이행 실패, 관측·호출 오류, 중단 사유는 위 표와 별도로 집계한다.

### 4-4. 통제 지문

- 새 조건만 `execution_stage`, 기준 실행 지문, 생성 T 묶음의 해시를 통제 지문에 넣는다.
- 새 코드는 별도 모듈(예: `pizzabench/staged_execution.py`)에 두고 이 조건의 `source_files`에만 넣는다. 공용 파일은 바꾸지 않아 다른 평가의 지문이 그대로 유지되게 한다.
- `ToolEnvironment`의 검사를 건너뛰는 옵션은 기본값을 기존 동작으로 둔다. 이 변경이 `game_cli.py`에 들어가면 그 파일을 소스 해시에 포함한 평가의 지문이 바뀌므로, 우회는 새 모듈 안에서 처리하는 방안을 먼저 검토한다.

### 4-5. 중단 사유 구분 (선행 수정)

현재 코드는 컨텍스트 초과와 시간 초과를 구분하지 못한다.

- HTTP 400은 본문 없이 "요청 형식 거부"로만 남는다.
- 응답 시간 초과는 `providers.request_json`에서 연결 오류와 합쳐지고(`pizzabench/providers.py:86`), "서비스 연결 오류"로 기록된다.

짝 실험 전에 다음을 기록하도록 고친다.

- 시간 초과를 별도 코드로 기록
- HTTP 400 응답 본문 일부를 키와 요청 본문 없이 보존
- 요청마다 입력 토큰 수(반환된 경우)와 `prompt_characters`

이 수정은 `providers.py`의 서비스 지문을 바꾸므로, 시점과 범위를 따로 정한다.

## 5. 테스트 계획 (모의 응답, 실제 API 없음)

- 생성 T가 재생 통과인 문항과 실패인 문항이 모두 모델 실행까지 가는지
- 생성 T가 없거나 주방 동작이 아닌 호출이 있는 문항은 `ineligible`이고 모델 호출이 0인지
- 기준과 다른 제공자, 모델, 문항, 데이터, NLU 조건을 거부하는지
- 짝 집계 네 칸과 미완료 분류가 문항 기록과 일치하는지
- 다른 평가(e2e, tool-use, nlu, reasoning, planning, staged-e2e, computer-use)의 통제 지문이 변경 전과 같은지
- 재개 시 완료 문항을 보존하고, 기준 실행이 바뀌면 거부하는지

## 6. 범위 밖

- 기존 공식 결과와 진행 중인 실험은 수정하지 않는다.
- 좌표 호출이 토큰 부담에 기여하는 정도의 측정은 별도 과제다.
- Computer Use로 생성 T를 실행하는 확장은 이 계획 뒤에 검토한다.

## 7. 순서

1. 중단 사유 구분 수정과 테스트 (4-5)
2. 새 모듈, 기준 실행 읽기, `ineligible` 처리
3. 모델 직접 실행과 기록, 짝 집계
4. 통제 지문과 재개 검증
5. 소수 문항 모의 실행 후 실제 모델 파일럿 (비용 추정 후 승인)
