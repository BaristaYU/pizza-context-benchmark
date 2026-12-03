# Pizza Context Benchmark

Good Pizza, Great Pizza의 영어 손님 주문 100개로 LLM의 주문 이해, 추론, 계획, 제작을 평가합니다. 손님이 말한 내용을 주문서로 옮기는 능력과, 공통 메뉴와 주방 규칙을 적용해 주문을 완성하는 능력을 따로 볼 수 있습니다. 사람과 모델은 같은 좌표 기반 모의 주방 `mock-kitchen-4`를 사용합니다.

독립 NLU·Reasoning·Planning·Tool Use·Computer Use와 두 E2E 모드를 실행할 수 있습니다. 영어 100문항의 공식 데이터 `english100-v3`는 숙련자·입문자 컨센서스 L과 제작 조건 A를 검수해 반영했습니다. [구현과 검수 현황](docs/project_status.md) · [vLLM 실험 시작](docs/vllm_experiment.md)

## 빠른 시작

저장소 루트에서 Python 3.10 이상으로 실행합니다. 게임 GUI와 L 작성 도구에는 Tkinter가 필요합니다. Windows에서 화면 조작을 평가하는 Computer Use에는 Pillow도 필요합니다. [Computer Use 설치와 실행](docs/model_runs.md#computer-use-평가)

```powershell
python -m pizzabench.game
```

게임 화면에서 주문을 골라 직접 만들어 볼 수 있습니다. 아래 첫 명령은 화면 없이 올리브 피자 예시 계획을 재생해 채점합니다. 둘째 명령은 Reasoning 한 문항의 비용을 로컬에서 추정합니다. 두 명령은 API 키 없이 실행할 수 있습니다.

```powershell
python -m pizzabench.game --headless --case practice_olive --plan examples/mock_game_olive.json
python scripts/run_benchmark.py --task reasoning --provider anthropic --cases en100_004 --estimate-cost
```

## Q-SLATE 데이터 구조

![Pizza Context Benchmark의 Q-SLATE 로고](assets/Q-SLATE.png)

한 문항은 다음 여섯 요소를 같은 `id`로 연결합니다. 저장된 S는 제작하기 전의 초기 상태 S₀입니다.

| 기호 | 이름 | JSONL 필드 | 답하는 질문 |
| --- | --- | --- | --- |
| Q | Question | `question` | 손님이 처음에 뭐라고 했고, 다시 물으니 어떻게 답했는가? |
| S | State | `state` | 주방에 어떤 재료와 피자가 있고, 제작이 어디까지 진행됐는가? |
| L | Linguistics | `linguistics` | 공개된 주문을 어떤 선택지의 주문서로 이해했는가? |
| A | Answer | `answer` | 메뉴와 제작 규칙을 적용하면 완성 주문이 어떤 조건을 만족해야 하는가? |
| T | Tool-Calling | `tool_calling` | 초기 주방에서 어떤 도구를 어떤 순서와 인자로 호출할 것인가? |
| E | Execution | `execution` | 주방에서 어떤 호출이 실행됐고, 최종적으로 무엇이 제출됐는가? |

단계 연결형 E2E에서는 Q를 읽어 L을 만들고, L과 공통 메뉴로 A를 정합니다. Planning은 A와 S₀를 사용해 T를 만들고, 주방이 S₀에서 T를 재생해 E를 남깁니다.

```mermaid
flowchart LR
    Q["Q · 주문"] -->|NLU| L["L · 주문서"]
    L -->|Reasoning| A["A · 제작 요구조건"]
    A -->|Planning| T["T · 행동 계획"]
    S["S₀ · 초기 주방"] --> T
    S --> E["E · 실행 기록"]
    T -->|주방에서 재생| E
```

영어 100문항은 Good Pizza, Great Pizza 위키의 일반 주문에서 이 주방으로 만들 수 있는 사례를 구조 난이도 하 33개, 중 33개, 상 34개로 뽑았습니다. `benchmark_cases.jsonl`에 한 줄당 한 문항을 저장하며, `source`에는 위키 위치와 레시피 근거를, `review`에는 검수 상태를 기록합니다. `environment_version`은 상태와 도구 호출이 따르는 주방 버전입니다. [영어 100문항](data/english100/benchmark_cases.jsonl) · [선정 기준](data/english100/selection.json) · [위키 출처와 라이선스](data/wiki/README.md)

아래에서는 같은 문항 `en100_004`를 사용합니다.

### Q · 주문 원문

`order_text`는 최초 주문입니다. `clarification_text`는 직접 E2E에서 모델이 `clarify`를 호출하거나 사람이 **네?**를 눌렀을 때 한 번 공개됩니다. NLU와 단계 연결형 E2E에서는 최초 주문과 재확인까지 본 주문을 별도 조건으로 실행합니다.

```json
{
  "language": "en",
  "order_text": "Feels like an all meat pizza kind of day. Not the fancy meats though.",
  "clarification_text": "Just sausage and pepperoni. The classic meats."
}
```

`question.difficulty.ocs`는 A에서 계산한 제작 구조 난이도입니다. `difficulty.lcs.initial`과 `difficulty.lcs.clarified`는 검수자가 각각 최초 주문과 재확인까지 읽고 고르는 이해 난이도입니다. 이해 난이도는 수집 전까지 `null`입니다. [난이도 기준](docs/linguistics_form.md#난이도)

### S · 주방 상태

S₀에는 재고, 주방 설정, 피자와 오븐 상태 등 실행을 복원할 값이 들어갑니다. 영어 100문항은 첫 피자를 만들기 전의 같은 상태에서 시작합니다. 일반 도우와 밀 도우, 토핑 28종은 각각 100개씩 준비합니다. 토마토 소스, 페스토 소스, 치즈는 각각 100판에 바를 수 있는 양이며 실제로 칠한 격자 비율만큼 차감합니다.

```json
{
  "environment_version": "mock-kitchen-4",
  "config": {"oven_seconds": 6.0, "workbench_capacity": 3},
  "pizza_count": 0,
  "pizzas": [],
  "submitted": false
}
```

위는 초기 S의 일부입니다. 제작이 진행되면 피자의 `stage`와 재고가 바뀝니다. 내부 스냅샷에는 토핑 좌표, 소스·치즈 격자, 커팅 각도와 되돌리기 이력이 들어갑니다. CLI의 `observe`는 현재 주방과 영역별 도포율을 공개합니다. 화면 평가에서는 모델이 제작 창의 스크린샷을 관찰합니다. [주방 규칙과 State](docs/mock_game.md#실행-기록과-재현)

### L · 주문서

L은 `l-form-v3` 형식의 공통 객관식 주문서입니다. `pizzas`의 항목 수로 판수를 표현하고, 각 피자의 `sides`에서 재료·레시피·제외 조건을 참과 거짓으로 기록합니다. 일반 피자는 면 하나, 반반 피자는 면 두 개를 사용합니다. 토마토·페스토·소스 빼기 중 체크한 항목이 없으면 작성 도구에는 **소스 무관(기본)**이 표시됩니다. 손님이 하와이안 피자를 페스토로 만들어 달라고 하면 하와이안과 페스토를 체크하고, 다음 Reasoning 단계가 메뉴와 소스 요청을 적용합니다. [전체 주문서 형식과 작성 규칙](docs/linguistics_form.md)

이 문항의 공식 L에서 참인 면 선택지만 뽑으면 다음과 같습니다. 두 주문서 모두 피자 한 판입니다.

| 주문서 | 읽은 문장 | 체크된 항목 |
| --- | --- | --- |
| `initial` | 최초 주문 | 고기 범주 `category_meats` |
| `clarified` | 최초 주문과 재확인 | 소시지 `sausage`, 페퍼로니 `pepperoni` |

### A · 제작 요구조건

A는 완성 피자가 만족해야 할 조건입니다. 위키 레시피와 주문에서 지정한 재료, 굽기, 조각 수 등을 반영합니다. 이 문항의 A는 소시지와 페퍼로니, 소스와 치즈가 들어간 피자 한 판을 요구합니다. 소스 종류는 자유이며, 나열된 재료는 모두 전체 영역에 적용합니다.

```json
{
  "pizza_count": 1,
  "pizzas": [
    {
      "sauce": ["any"],
      "cheese": true,
      "toppings": ["pepperoni", "sausage"],
      "topping_placement": {"pepperoni": "whole", "sausage": "whole"},
      "cheese_placement": "whole",
      "sauce_placement": {"any": "whole"}
    }
  ]
}
```

- 소스 `["any"]`는 종류가 자유로운 소스 있음이고, `[]`는 소스 없음입니다. `sauce` 필드가 생략되면 사용 여부도 자유입니다.
- `toppings`에 나열한 종류는 정확히 일치해야 합니다. 그 토핑의 수량을 생략하면 종류마다 최소 한 개를 허용합니다. 수량을 지정하면 정수, 범위, 반쪽별 조건을 검사합니다.
- 소스·치즈·토핑의 적용 영역은 따로 검사합니다. `whole`은 재료가 양쪽에 적용된 상태를 뜻합니다. 방향 없는 반반에서 `allow_half_swap`이 참이면 전체 좌우를 함께 바꿀 수 있습니다.
- 여러 피자는 제출 순서와 관계없이 일대일로 대응시킵니다. `alternatives`가 있으면 완성 주문 대안 하나의 조건을 모두 만족해야 합니다.

[수량과 영역의 표현](docs/schema_rules.md#a의-제작-요구조건) · [실행 채점](docs/execution_scoring.md)

### T · 행동 계획

T는 S₀에서 A를 만족시키기 위한 도구 호출 배열입니다. 각 호출에 `tool`과 `args`를 기록하고, 피자 대상은 `pizza` ID로 지정합니다. 예시 문항의 참조 T는 도우를 만들고 펴서 토마토 소스와 치즈를 바릅니다. 이어 페퍼로니와 소시지를 좌표에 놓고, 구운 뒤 세 방향으로 잘라 여섯 조각을 만들고 포장합니다. 아래는 첫 세 호출입니다.

```json
[
  {"tool": "create", "args": {"dough": "regular"}},
  {"tool": "spread", "args": {"pizza": 1}},
  {"tool": "fill", "args": {"pizza": 1, "item": "sauce", "kind": "tomato", "region": "whole"}}
]
```

참조 계획은 도우·굽기·조각 수가 미지정이면 일반 도우, 오븐 1회, 6조각을 선택합니다. 종류가 자유인 소스는 토마토를 사용하고, 수량이 없는 토핑은 전체 16개, 반쪽 8개를 놓습니다. 이 문항의 T는 토핑을 종류별로 16개씩 놓습니다. 제작 채점은 A에 적힌 토핑 종류·영역과 최소 수량을 적용합니다. [참조 기본값](data/english100/manifest.json) · [도구와 인자](docs/mock_game.md#도구-api)

### E · 실행 기록

E는 실행에서 얻은 `trace`와 `final_state`입니다. `trace`에는 호출 순서, 도구, 인자, 성공 여부와 오류가 들어갑니다. 마지막 State에는 피자와 재고, 좌표 등 실제 결과가 남습니다. 다음은 예시 문항의 마지막 참조 호출과 최종 상태의 일부입니다.

```json
{
  "trace": [
    {
      "step": 11,
      "time": 6.0,
      "tool": "serve",
      "args": {"pizza": 1},
      "ok": true,
      "result": {"id": 1, "stage": "submitted", "location": "submitted"}
    }
  ],
  "final_state": {"pizza_count": 1, "submitted": true}
}
```

참조 E는 검증한 T를 주방에서 재생해 만듭니다. 현재 영어 100문항의 참조 계획은 모두 재생과 제작 채점을 통과했습니다. CLI 세션에서는 피자마다 `serve`로 포장한 뒤 `finish`로 주문을 전달하고, 실제 E의 제출 상태와 A 충족 여부를 채점합니다. [참조 실행 검증 결과](data/english100/validation.json) · [CLI 전달과 채점](docs/tool_use_cli.md)

## 평가 방법

독립 평가는 해당 Task에 필요한 앞 단계의 참조값을 입력으로 사용합니다. 이를 통해 이전 단계에서 발생한 오류와 이번 단계의 결과를 구분할 수 있습니다. 직접 E2E에서 모델은 주문, 관측 가능한 주방 상태, 메뉴와 도구 명세를 받으며 각 문항은 새 대화에서 시작합니다. 두 E2E 모드에서 참조 A는 제작이 끝난 뒤 채점에 사용합니다.

| 평가 | `--task` | 입력 | 결과와 통과 기준 |
| --- | --- | --- | --- |
| NLU | `nlu` | 최초 Q 또는 최초 Q와 재확인 문장 | 생성 L의 형식과 참조 주문서 선택지 일치 |
| Reasoning | `reasoning` | 재확인까지 반영한 참조 L, 공통 메뉴 | 생성 A의 형식과 참조 제작 요구조건 일치 |
| Planning | `planning` | 참조 A, S₀, 제작 도구 명세 | 생성 T를 재생해 A를 만족하고 제출. 실행 가능한 다른 계획도 인정 |
| Tool Use | `tool-use` | 참조 T, S₀, 제작 도구 명세 | 실제 호출의 도구·대상·인자·순서와 최종 A 충족 및 제출 |
| Computer Use | `computer-use` | 참조 T를 정리한 제작 단계, 주방 화면, 화면 조작 도구 | 클릭·드래그·스크롤로 수행한 제작 단계와 최종 A 충족 및 제출 |
| 직접 E2E | `e2e` | Q, 공개 주방 상태, 메뉴, 제작 도구 명세 | 조작을 완료해 A를 만족하는 피자를 제출 |
| 단계 연결형 E2E | `staged-e2e` | 주문, S₀, 메뉴, 제작 도구 명세와 앞 단계의 모델 출력 | 생성 L·A·T를 연결하고 T를 재생해 참조 A 충족 및 제출 |

NLU와 단계 연결형 E2E의 `--nlu-stage initial`은 최초 주문만 보여 줍니다. `--nlu-stage clarified`는 재확인 문장을 함께 보여 줍니다. 두 E2E의 주문 성공률은 시도한 문항 중 참조 A를 만족해 제출한 문항의 비율입니다. 형식 오류, 조건 불일치, 실행 오류는 문항별 기록에서 확인할 수 있습니다. [Task별 평가 규칙](docs/benchmark_rules.md) · [실행 채점](docs/execution_scoring.md)

### 정답 대체와 실패 분석

단계 연결형 E2E 결과를 `--baseline`으로 주고 `--replace-stage`에 `l`, `a`, `t` 중 하나를 지정하면 해당 단계에 참조값을 넣어 다시 평가합니다. 예를 들어 A를 대체하면 기준 실행에서 생성한 L을 그대로 두고 참조 A로 새 계획을 생성합니다. 같은 문항의 통과 여부가 어떻게 변했는지는 `substitution_comparison.json`에서 확인할 수 있습니다. [정답 대체 실험](docs/model_runs.md#정답-대체-실험)

`scripts/analyze_failures.py`는 저장된 실행을 문항 ID로 연결해 형식·조건·실행 오류와 중단 지점을 보여 줍니다. `scripts/compare_runs.py`는 같은 통제 조건을 사용한 실행의 공통 완료 문항으로 성공률을 비교합니다. [문항별 실패 분석](docs/model_runs.md#문항별-실패-분석) · [실행 비교](docs/model_runs.md#통제-지문과-실행-비교)

## 모델 실행과 결과

GUI와 CLI는 Gemini·OpenAI·Anthropic과 로컬 vLLM 연결을 지원합니다. 외부 API를 사용하려면 `configs/api_keys.example.json`을 같은 폴더에 `api_keys.local.json`으로 복사해 사용할 키를 넣습니다. `api_keys.local.json`은 Git에서 제외됩니다. [API 키 설정](configs/README.md) · [모델과 가격](configs/agent_models.json) · [vLLM 실험 인수인계](docs/vllm_experiment.md)

아래는 비용을 먼저 추정하고 한 문항을 실행하는 예시입니다. `--max-cost`는 문항별 추정 비용 한도이며, 요청을 보내기 전에 확인하므로 마지막 요청의 비용이 한도를 넘을 수 있습니다.

```powershell
python -m pizzabench.game_cli --case en100_004 --ai-provider anthropic --estimate-cost
python -m pizzabench.game_cli --case en100_004 --ai-provider anthropic --max-cost 0.10
```

- **GUI**에서는 서비스, 모델, 사고 수준을 고른 뒤 **현재 문항** 또는 **전체 문항**을 실행합니다. **SLATE 데이터**에서 주문과 응답을 보고 **채점 결과**에서 판정과 보고서를 열 수 있습니다.
- **배치**는 `scripts/run_benchmark.py`에서 실행합니다. 기본은 직접 E2E 10문항입니다. `--task`로 평가를 고르고, `--cases`로 문항 ID를 지정하거나 `--max-cases 100`으로 영어 전체 문항을 실행합니다. `--model`로 모델 ID를 고정할 수 있으며 기본 요청 간격은 3초입니다.
- **이어 실행**은 같은 데이터·코드·모델·설정에서 `--resume`으로 기존 폴더를 지정합니다. 판정을 얻은 문항을 보존하고 재시도 대상은 초기 상태에서 시작합니다. [비용 한도와 배치 옵션](docs/model_runs.md#배치-실행과-이어-실행)

배치와 분석 결과는 `configs/results_dir.local.txt`에 지정한 저장소 밖의 폴더에 둡니다. 설정이 없으면 저장소 옆 `../pizza-benchmark-results/`를 사용합니다. 배치에는 문항별 JSON, `summary.json`, `run_manifest.json`과 이전 시도의 `history/`를 남깁니다. 직접 E2E의 `report.html`은 결과를 브라우저에서 확인할 때 씁니다. 한 문항 CLI의 전체 기록은 `--output`으로 경로를 정해 저장할 수 있습니다. [결과 디렉터리](docs/model_runs.md#실행-결과-디렉터리)

## L 작성과 검수

```powershell
python scripts/build_l_annotator.py --output dist/L_annotator_v3
```

`dist/L_annotator_v3.zip`에는 공개 문항과 주문서 양식, 실행 파일이 들어갑니다. 압축을 풀어 `실행하기.bat`을 열고, 문항마다 최초 주문과 **네?** 뒤의 주문으로 L 두 장과 이해 난이도 두 값을 기록합니다. 영어 100문항의 두 독립 작성본과 컨센서스는 역할명으로 공개했습니다. [익명 작성본과 합의 보고서](docs/annotation_consensus.md)

팀 검수에서는 L의 선택지 차이를 확인하고, A는 주문·재확인·원본 레시피와 대조합니다. Q·A·검수 기록이 바뀌면 `python -m pizzabench.english100`으로 파생 데이터를 다시 만듭니다. [팀원 작성과 대조 절차](docs/linguistics_form.md#초안과-ground-truth)

## 폴더 안내

| 폴더 | 역할 |
| --- | --- |
| [data/](data/README.md) | 영어 100문항, Task별 내보내기, 메뉴, 위키 원본 |
| [configs/](configs/README.md) | 모델·가격, API 키 형식과 결과 저장 설정 |
| `pizzabench/` | 좌표 기반 주방, 평가 단계, 모델 실행 어댑터와 채점기 |
| `scripts/` | 문항 선정, 배치, 실패 분석과 비교, 어노테이터 빌드 명령 |
| `tools/` · `dist/` | L 어노테이터 원본과 로컬에서 만든 배포 ZIP |
| `tests/` | 데이터 재생, 입력 분리, 채점, GUI와 도구 실행 검증 |
| `examples/` | 로컬에서 재생할 피자 제작 계획과 JSONL 호출 예시 |
| [legacy/](legacy/README.md) | 이전 주방 `0.2`, 샘플과 당시 JSON 예시·설계안 |
| `docs/` · `assets/` | 상세 명세와 문서 이미지 |

### 상세 문서

| 문서 | 내용 |
| --- | --- |
| [작업 인수인계](HANDOFF.md) · [프로젝트 현황](docs/project_status.md) | 구현 범위와 공식 평가 준비 |
| [실험 결과 분석 보고서 양식](docs/experiment_report_template.md) | 모델·실행 조건·결과·실패 원인을 공통 형식으로 기록 |
| [데이터 구조](docs/schema_rules.md) · [L 주문서 형식](docs/linguistics_form.md) | 저장 필드, 모델 입력과 L 작성 규칙 |
| [평가 규칙](docs/benchmark_rules.md) · [실행 채점](docs/execution_scoring.md) | Task별 평가 계약과 통과 기준 |
| [모의 게임](docs/mock_game.md) · [피자 제작 조건](docs/pizza_domain_rules.md) · [CLI 도구](docs/tool_use_cli.md) | 제작 규칙, 도구와 JSONL 프로토콜 |
| [모델 실행](docs/model_runs.md) | 비용 추정, 모델 설정, 실행·재시도·비교 |

## 검증

```powershell
python -m unittest discover -s tests
```

로컬 주방과 모의 모델 응답을 사용해 참조 계획 재생, 단계별 입력 분리, 채점, GUI와 어노테이터를 확인합니다.

## English

Pizza Context Benchmark contains 100 English customer orders from the *Good Pizza, Great Pizza* wiki. Each case links **Q** (order and clarification), **S** (initial kitchen state), **L** (initial and clarified order forms), **A** (requirements for the finished pizzas), **T** (ordered tool calls), and **E** (execution trace and final state). The current L and A references are pending team review. [Cases](data/english100/benchmark_cases.jsonl) · [Data formats](docs/schema_rules.md)

Independent NLU, Reasoning, Planning, Tool Use, and Computer Use test specific steps. Direct E2E starts from the order and kitchen tools. Staged E2E passes generated L, A, and T through separate calls, then replays T in the kitchen. In both E2E modes, a case passes when the submitted order satisfies the reference A. Tool Use and Computer Use also check adherence to the supplied plan. [Evaluation design](docs/benchmark_rules.md) · [Model runs](docs/model_runs.md)
