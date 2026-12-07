# 모델 API로 주방 실행하기

`pizzabench.game_cli`가 표준 입력으로 받던 도구 호출을 모델 API가 보내도록 연결한 기능이다. 모델은 CLI 세션과 같은 `ToolEnvironment`에서 주문을 읽고, 좌표 기반 `Kitchen`(`mock-kitchen-4`)을 조작한 뒤 `finish`를 호출한다. 채점은 사람이 GUI에서 만들 때와 같은 코드로 한다. 화면(`game.py`)과 JSONL 프로토콜은 바뀌지 않았다.

배치 실행은 이전 시도와 결과 보고서를 남긴다. 게임 화면에서도 배치를 시작하고 보고서를 열 수 있다.

## 게임 화면에서 실행하기

```powershell
py -m pizzabench.game
```

`game.py`는 패키지 안의 모듈을 불러오므로 파일 경로로 직접 실행하지 않고 `-m`으로 실행한다. 화면은 기본으로 영어 100문항(`data/english100/benchmark_cases.jsonl`)과 연습 주문 4개를 불러온다. 다른 문항 파일은 `--data`로 지정한다.

상단 AI 막대에서 서비스(`gemini`, `openai`, `anthropic`, `vllm`)와 모델, 사고 수준을 고르고, 현재 문항과 전체 문항 중 실행 범위를 정한 뒤 `AI 실행`을 누른다. 현재 문항은 모델이 화면의 주방을 직접 조작하므로 진행 과정이 그대로 보인다. 전체 문항은 배치 엔진으로 실행하며, 시작 전에 예상 비용을 보여 주고 확인을 받는다. `중지`는 진행 중인 요청이 끝난 뒤 멈춘다. 모델이 실행하는 동안에는 손으로 주방을 조작할 수 없다.

`SLATE 데이터`는 위에서부터 현재 문항, Q, 모델 출력, SLATE 비교를 보여 준다. 모델 출력의 진행 과정 탭은 요청마다 사고와 글, 도구 호출과 결과를 쌓고, 원본 응답 전체 탭은 서비스가 돌려준 응답을 그대로 보여 준다(서명과 암호화된 값만 길이로 줄인다). 실행 중에도 실시간으로 갱신된다. SLATE 비교는 S, L, A, T, E마다 정답과 실행 중 얻은 값을 보여 준다. 모델이 생성한 L과 A는 단계 연결형 E2E의 문항별 JSON에서 확인한다. Computer Use는 별도의 제작 전용 창을 관측한다. `채점 결과`는 이번에 사람과 모델이 완료한 문항의 주문 조건 충족, 요청 수, 추정 비용을 보여 주고 전체 문항 실행의 HTML 보고서를 연다. [단계 연결형 E2E](#단계-연결형-e2e)

화면은 CLI와 같은 환경을 제공하도록 맞췄다. 버튼이나 조작 하나가 CLI 도구 호출 하나에 대응한다(`오븐에 굽기`는 `bake`, 토핑 클릭이나 드래그는 `place_toppings`, `커터 선택` 후 드래그는 `cut`). 다시 만들기, 다음 주문, 기록 저장은 CLI에 없는 기능이라 없앴고, 문항 선택은 상단 막대로 옮겼다. 모든 버튼은 항상 누를 수 있고, 할 수 없는 동작이면 CLI와 같은 오류를 하단 줄에 표시한다. 재확인 문장이 있는지도 CLI처럼 `네?`를 눌러야 알 수 있다. 다음 행동 안내 문구, 만들기 버튼의 순서 번호, 배치 가이드 점은 CLI에 없는 힌트라서 뺐다.

## 키 설정

`configs/api_keys.local.json`에 `pizza_gpt_api`, `pizza_gemini_api`, `pizza_claude_api` 이름으로 키를 넣는다. 인증을 사용하는 로컬 서버의 키는 `pizza_vllm_api`에 넣는다. 이 파일은 Git에서 제외된다. 설정된 환경변수가 파일보다 우선한다. 다른 위치의 파일은 `--api-keys`로 지정한다. [키 이름과 환경변수](../configs/README.md#키-파일)

```json
{"pizza_gpt_api": "...", "pizza_gemini_api": "...", "pizza_claude_api": "...", "pizza_vllm_api": ""}
```

키는 요청 헤더에만 들어간다. 결과 파일·오류 메시지·보고서에는 기록하지 않으며, 배치 결과는 저장 전에 키 문자열을 `[REDACTED]`로 바꾼다.

## 지원 서비스

| 서비스 | API | 기본 모델 |
| --- | --- | --- |
| `gemini` | `generateContent` | `gemini-3.1-flash-lite` |
| `openai` | Responses | `gpt-6-luna` |
| `anthropic` | Messages | `claude-haiku-5-5` |
| `vllm` | vLLM의 OpenAI 호환 Chat Completions | `configs/agent_models.json`의 로컬 모델 |

모든 어댑터는 Python 표준 라이브러리로 HTTP를 호출한다. 기본 모델은 저비용 연결 확인용이다. 비교 실험은 `scripts/run_benchmark.py --model`이나 `pizzabench.game_cli --ai-model`로 모델 ID를 고정한다. 계정에서 쓸 수 있는 모델은 `--list-models`로 확인하며, 이 조회는 토큰을 쓰지 않는다. 2026-11-24에 `gemini`, `openai`, `anthropic`의 연결을 당시 기본 모델로 검증했다. [가격표와 기본 모델](../configs/README.md#모델과-가격)

모든 서비스에서 한 응답에 여러 도구를 호출하는 병렬 호출을 허용한다. Gemini는 병렬 호출을 끌 수 없으므로, OpenAI와 vLLM에도 `parallel_tool_calls=true`를 보내 조건을 맞췄다.

### 사고 내용의 보존과 표시

세 서비스 모두 서버에 대화를 저장하지 않으므로, 실행기가 매 요청마다 대화 전체를 다시 보낸다. 사고 내용은 서비스가 돌려준 형태 그대로 다음 요청에 다시 넣어야 이어진다. Claude는 thinking 블록, Gemini는 thought signature, OpenAI는 Responses API의 암호화된 reasoning 항목(`store: false`, `include: reasoning.encrypted_content`), vLLM은 `reasoning_content`를 다시 보낸다.

모니터링을 위해 사고 요약도 받는다. Claude는 `thinking.display: summarized`, Gemini는 `includeThoughts`, OpenAI는 `reasoning.summary: auto`를 쓴다. 표시 방식만 바뀌며 사고 자체와 과금은 같다.

사고 수준은 `--reasoning-effort low|medium|high`(화면의 사고 수준)로 세 서비스에 같은 값을 보낸다. Gemini의 `thinkingLevel`, OpenAI의 `reasoning.effort`, Claude의 `output_config.effort`로 바뀐다. 기본값은 medium이다. `default`를 고르면 각 모델의 기본값을 쓰는데, 기본값에서는 사고 여부가 서비스마다 다르다. 2026-11-25 실측에서 Claude Haiku 5.5는 기본값으로 사고했고, GPT-5.4 nano와 Gemini 3.1 Flash-Lite는 사고 토큰이 0이었다.

## 로컬 모델 (vLLM)

비교 후보는 Qwen3.8-27B와 Gemma 4 31B다. `configs/agent_models.json`의 `local_models`에는 모델 카드의 사고 모드 권장 샘플링과 요청 옵션이 있다. 공식 vLLM 가이드는 Qwen에 `qwen3_coder` 도구 파서와 `qwen3` 사고 파서를, Gemma에 `gemma4` 파서와 전용 채팅 템플릿을 사용한다. 서빙 버전, FP8 설정과 48GB GPU에서 가능한 컨텍스트 길이는 L/A 확정 후 실행으로 확인한다. [Qwen 모델 카드](https://huggingface.co/Qwen/Qwen3.8-27B) · [Qwen vLLM 가이드](https://recipes.vllm.ai/Qwen/Qwen3.8-27B) · [Gemma 모델 카드](https://huggingface.co/google/gemma-4-31B-it) · [Gemma vLLM 가이드](https://docs.vllm.ai/projects/recipes/en/stable/Google/Gemma4.html)

```powershell
python -m pizzabench.game_cli --case en100_007 --ai-provider vllm --ai-model Qwen/Qwen3.8-27B --base-url http://GPU서버:8000/v1
```

vLLM이 돌려주는 사고 내용(`reasoning_content`)은 다음 요청의 대화에 그대로 남긴다. 로컬 모델에는 등록된 API 토큰 단가가 없으므로 요청·도구 호출·시간 한도를 기준으로 실행 범위를 맞춘다. 실행 시간은 GPU와 설정의 영향을 받으므로 함께 기록한다. 공식 데이터는 준비됐으며 선택한 서버와 모델의 연결은 한 문항부터 확인한다. [vLLM 실험 시작 안내](vllm_experiment.md)

## 한 문항 실행

```powershell
python -m pizzabench.game_cli --case en100_007 --ai-provider anthropic --estimate-cost
New-Item -ItemType Directory -Force results | Out-Null
python -m pizzabench.game_cli --case en100_007 --ai-provider anthropic --max-cost 0.10 --output results/single_run.json
```

`--estimate-cost`는 생성 요청 없이 낙관·보수 비용을 계산한다. 낙관 추정은 모델이 참조 계획과 같은 호출을 한 턴에 하나씩 한다고 가정하고, 보수 추정은 `--max-requests`까지 모두 쓰며 턴마다 가장 큰 응답과 추론 400토큰이 붙는다고 가정한다. Gemini와 Anthropic의 무료 토큰 계산 API에는 해당 평가에서 허용하는 초기 입력과 도구 명세만 보낸다. API를 사용할 수 없으면 로컬에서 글자 수로 추정한다. 참조 계획을 재생해 얻은 대화는 항상 로컬에서 길이를 재고 고정 비율로 환산한다.

`--max-requests`가 참조 계획을 한 턴에 한 호출씩 실행하는 데 필요한 요청 수보다 작으면 낙관 추정의 비용이 보수 추정보다 높을 수 있다. 이때 요청 상한에 따른 규모는 보수 추정에서 확인한다.

직접 E2E는 A에서 생략한 소스·치즈·토핑 조건도 허용한다. 생성한 계획으로 제출과 A 충족까지 확인하면 보고서에 `profile_source`를 `verified_plan`으로 기록한다. 자동으로 재생 가능한 계획을 만들기 어려운 문항은 `initial_observation`으로 표시한다. 이 경우 낙관 비용은 `null`이고 보수 비용은 초기 주방 관측의 크기로 근사한다. 배치에 이런 문항이 포함되면 전체 낙관 비용도 `null`로 표시한다.

실행 결과는 요약을 출력하고, `--output`에는 전체 기록을 남긴다. 기록에는 실제 호출과 응답, 최종 상태, 주문 채점, 종료 이유, 요청 수, 토큰 사용량과 추정 비용이 들어간다.

| 옵션 | 기본값 | 뜻 |
| --- | --- | --- |
| `--max-requests` | 60 | 모델 요청 상한 |
| `--max-tools` | 150 | 도구 호출 상한 |
| `--max-seconds` | 900 | 실행 시간 상한 |
| `--max-cost` | 없음 | 문항별 추정 비용 한도. 0 이상의 유한한 USD 금액을 받는다 |
| `--seed` | 서비스 기본값 | 지원하는 API에 보낼 정수 seed. [실험 회차와 seed](#실험-회차와-seed) |
| `--request-interval` | 3 | 요청 시작 사이 간격(초) |
| `--rules` | 사용 안 함 | `docs/pizza_domain_rules.md`를 `ready` 이벤트 앞에 넣는 별도 실험 조건 |
| `--reasoning-effort` | medium | 세 유료 서비스에 같은 사고 수준(low, medium, high)을 지정. `default`는 각 모델의 기본값 |
| `--max-output-tokens` | Anthropic 8192, OpenAI 모델 기본값 | 단일 문항과 배치의 요청당 출력 토큰 한도. Anthropic과 OpenAI에 적용하며 실행 설정에 기록한다 |

비용 한도는 다음 요청을 보내기 전에 확인한다. 마지막 요청이 한도를 넘길 수 있다. CLI에서 0을 지정하면 모델 요청을 시작하지 않는다. GUI의 비용 입력은 양의 유한한 금액을 받는다. 단가는 `configs/agent_models.json`의 공개 가격이며 실제 청구서와 다를 수 있다. 단가가 없는 모델에는 비용 한도를 걸 수 없다.

## 모델에게 보이는 것

모델에게 보내는 첫 메시지는 CLI가 시작할 때 출력하는 `ready` 이벤트에서 도구 목록만 뺀 JSON이다. 여기에는 공개된 주문 문장, 관측 가능한 주방 상태, 메뉴(`data/menu.json`)가 들어 있다. 메뉴는 이름 붙은 피자의 구성과 토핑 범주를 알려 주는 환경 정보이며, 사람도 GUI의 메뉴판으로 같은 내용을 본다. 도구 목록과 각 도구의 설명은 API의 도구 정의로 전달한다. 작업 지시문이나 시스템 프롬프트는 넣지 않으므로, 모델은 게임 환경만 보고 무엇을 할지 스스로 정한다.

모델이 도구를 호출하지 않고 글로만 답하면, 지시 문장 대신 `observe`와 같은 현재 관측을 돌려준다. 정답 A와 참조 계획, 참조 실행은 채점 쪽에만 있다. 재확인 문장은 모델이 `clarify`를 호출할 때만 공개한다.

### S의 표현

CLI 프로토콜 4(`pizza-tools-jsonl-4`)는 주방 버전 4(`mock-kitchen-4`)를 따르고, 주문 실행 모드의 `ready`에 메뉴를 넣는다. 토핑은 좌표 목록을 받는 `place_toppings` 한 번으로 여러 개를 놓고, `bake`는 기다림 없이 바로 끝나 커팅대로 옮겨지므로 `wait`와 `take_out`은 없다. 제작 도구의 응답은 바뀐 피자의 상태만 담고 토핑 좌표는 빼며, 토핑 좌표를 포함한 전체 S는 `observe`로 받는다. 이 변경으로 영어 100문항의 참조 호출은 12,271회에서 1,885회로 줄었고, 100문항 전체 실행의 추정 입력은 약 25억 토큰에서 약 1,270만 토큰으로 줄었다.

도구 응답과 관측은 공개용 S를 돌려준다. 주방은 복원과 되돌리기를 위해 칠한 격자 칸(`coatings`)과 되돌리기 기록(`history`)을 내부에 보관한다. 공개용 S에서는 격자 칸 대신 재료별 영역 도포 비율(`coverage`, whole, left, right 각각 0부터 1)을 주고, 행동 기록인 되돌리기 기록은 뺀다. 토핑 좌표(`pieces`)는 실제 상태이므로 그대로 둔다.

이전에는 응답 하나가 약 1만 5천 자여서 한 문항의 마지막 요청이 13만 토큰을 넘었다. 지금은 응답이 약 500자에서 2,600자이고 마지막 요청도 약 2만 7천 토큰 이하다. 사람이 CLI로 받는 S와 모델이 받는 S는 같다. 채점과 저장되는 실행 기록(E)은 내부 상태를 사용한다.

## 실행 결과 디렉터리

GUI, CLI 배치와 분석 명령은 `configs/results_dir.local.txt`에 지정한 결과 디렉터리를 사용한다. 이 파일은 Git에서 제외되며 경로를 한 줄로 적는다. 상대 경로는 저장소 루트 기준이다. 결과는 Git에서 제외되는 저장소의 `results/`에 두므로 아래처럼 적는다. 설정 파일이 없으면 저장소 옆 `results/`를 사용한다.

```text
results
```

실험 보고서와 분석 산출물은 `results/reports/<이름>/`에 둔다.

| 경로 | 저장하는 기록 |
| --- | --- |
| `gui/` | GUI의 현재 문항 실행 |
| `run_*/` | GUI와 CLI의 직접 E2E 배치 |
| `nlu_initial_*/`, `nlu_clarified_*/`, `reasoning_*/`, `planning_*/` | 언어 이해, 추론, 계획의 독립 평가 |
| `tool_use_*/`, `computer_use_*/`, `staged_e2e_*/` | 도구·화면 조작과 단계 연결형 E2E. 정답 대체 조건은 이름에 `replace_l`, `replace_a`, `replace_t`를 추가한다 |
| `failures_*/`, `comparison_*/` | 문항별 실패 분석과 저장된 실행 비교 보고서 |

배치와 분석 명령에는 `--output-dir`을, 한 문항 CLI에는 `--output`을 쓸 수 있다. 이어 실행은 `--resume`으로 기존 실행 폴더를 직접 지정한다.

배치는 문항별 최신 결과를 `<문항 ID>.json`에 저장한다. 집계나 실행 상태 파일과 이름이 겹치는 ID는 `cases/` 아래에 저장한다. 예를 들어 ID가 `summary`면 문항 결과는 `cases/summary.json`이고 전체 집계는 실행 폴더의 `summary.json`이다. 집계의 `rows[].result_file`에 문항 결과의 상대 경로를 기록한다. 사용자 지정 문항 ID는 대소문자를 무시해도 고유해야 한다.

## 배치 실행과 이어 실행

```powershell
python scripts/run_benchmark.py --provider anthropic --estimate-cost
python scripts/run_benchmark.py --provider anthropic --max-cost 0.30 --max-total-cost 2.00
python scripts/run_benchmark.py --provider anthropic --max-cost 0.30 --max-total-cost 2.00 --resume results/run_20261127_...
```

선택 옵션을 생략하면 영어 100문항 중 앞 10개를 실행한다. `--max-cases 100`으로 전체 문항을 실행할 수 있다. `--cases`로 문항 ID를 직접 지정하면 입력한 순서대로 모두 선택한다. 여기에 `--max-cases`도 지정하면 그 상한까지 선택한다. `--include-practice`로 한국어 연습 주문 4개를 포함할 수 있다. 다른 Q-SLATE 파일은 `--data`로 지정한다. 주방을 사용하는 Task는 모델 요청 전에 초기 상태를 확인한다. 명시한 S는 `mock-kitchen-4`와 호환돼야 한다. [구형 환경과 데이터](../legacy/README.md)

직접 E2E의 배치 폴더에는 문항별 JSON, `history/`의 시도 이력, `summary.json`, `report.html`이 들어간다. 일반 배치에서 이어 실행하면 API·환경 오류, 사용자 중단, 문항별 한도 종료와 미실행 문항을 다시 시도한다. HTTP 429를 받으면 배치를 멈추고 남은 문항을 미실행으로 남긴다. `--max-total-cost`는 이번 실행에서 쓴 추정 비용의 합이 한도에 이르면 다음 문항을 시작하지 않는다.

### 공식 실행 재개

공식 평가의 각 회차에서는 문항별 시간·요청·도구·비용 한도에 도달한 결과를 보존한다. `--official --resume`은 같은 통제 조건으로 미실행 문항과 사용자 중단·API 오류·환경 오류가 발생한 문항을 복구한다. `--max-total-cost`는 명령 한 번에 적용한다. 이 한도가 먼저 걸린 문항은 `cost_limit_scope: "batch"`로 기록하고, 시작하지 못한 문항과 함께 이어서 실행할 수 있다. 문항별 비용 한도에도 도달했다면 문항별 한도 결과를 보존한다. 재시도 이력과 누적 사용량은 해당 회차에 남고, 적용한 기준은 `run_manifest.json`과 `summary.json`의 `resume_policy`에 기록한다.

Anthropic Messages의 거절, OpenAI Responses의 명시적 거절과 `content_filter` 중단, Gemini의 입력 차단과 콘텐츠가 필터링된 후보 종료는 문항의 거절 결과로 기록한다. 제공자가 보낸 중단 사유와 사용량을 보존하고, 응답에 포함된 불완전한 텍스트와 도구 호출은 기록용으로만 사용한다. [Anthropic 중단 사유](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons) · [OpenAI Responses 응답 형식](https://developers.openai.com/api/reference/resources/responses/methods/create) · [Gemini 후보 종료 사유](https://aistudio.google.com/api-reference/generate-content#Resource:Candidate)

요약은 거절 건수(`model_refusals`)와 API 오류 건수(`api_errors`)를 구분한다. 거절 문항은 시도 기준 성공률에 실패로 포함한다. 완료 기준 성공률과 형식 오류율은 완료한 문항으로 계산하고, 유효 응답 성공률은 그중 형식 오류가 없는 응답을 분모로 쓴다. 공통 완료 비교는 모든 실행에서 완료한 문항에 적용한다.

Anthropic의 실제 청구는 거절 유형과 출력 시점에 따라 달라질 수 있다. 실행 결과의 비용은 서버가 보낸 사용량과 등록 단가를 사용한 추정치다. [Anthropic 거절 응답과 과금](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback#how-refusals-are-billed)

### 공식 평가 시작 순서

1. [합의한 L과 A 저장](linguistics_form.md#합의한-l과-a-저장)을 마친 뒤 `python -m pizzabench.english100`을 실행한다. `data/english100/manifest.json`에서 `review_status`가 `approved`이고 `approved_count`가 100인지 확인한다. `validation.json`에서 참조 실행이 100건 통과했는지 확인한다.
2. 로컬 검증은 `python -m unittest discover -s tests`로 실행한다. 모의 모델 응답으로 평가 입력과 결과 파일을 확인한다. Computer Use를 평가할 환경에서는 Windows, Tkinter와 Pillow가 준비돼 있어야 한다.
3. vLLM이 준비되면 `--list-models`로 서버에 등록된 ID를 확인하고, 그 ID로 한 문항을 먼저 실행한다. 아래 예시는 최초 주문을 주는 NLU다. 함수 호출이나 화면 입력을 평가하는 경우 해당 Task도 한 문항에서 확인한다. 유료 API는 본 실험과 같은 문항 집합으로 비용을 추정한다.
4. 공식 실행은 `scripts/run_benchmark.py`에 `--official`을 붙인다. 실행기는 선택한 모든 문항의 L/A 승인과 현재 파생 파일이 재생성 결과와 같은지 모델 요청 전에 확인한다. GUI 배치와 일반 배치 명령은 파일럿에 사용할 수 있다. 공식 정답 대체 실험에는 같은 버전과 조건으로 저장한 공식 기준 실행을 지정한다.
5. 영어 100문항 전체는 `--max-cases 100`을 지정한다. 각 Task의 모델 ID, 문항 집합, NLU 입력 조건과 회차를 기록한다. 끝난 뒤 `summary.json`의 선택·시도·완료 수와 중단 사유를 확인한다. 재시도할 문항이 있으면 같은 `--official`과 실행 조건으로 `--resume`을 사용한다.

```powershell
$pizzaVllmEndpoint = 'http://localhost:8000/v1'
python -m pizzabench.game_cli --list-models --ai-provider vllm --base-url $pizzaVllmEndpoint
$pizzaVllmModel = '서버에 등록된 모델 ID'
python scripts/run_benchmark.py --official --provider vllm --model $pizzaVllmModel --base-url $pizzaVllmEndpoint --task nlu --nlu-stage initial --cases en100_001
```

`run_manifest.json`과 `summary.json`의 `data.dataset`에 데이터 파일 해시와 확인 가능한 버전을 기록한다. `data.selection`에는 실제 선택한 문항의 L 승인, A 승인과 둘 다 승인한 건수 및 문항별 상태를 기록한다. `data.official`과 `data.consistency`에서 공식 실행 여부와 파생 파일 검증 상태를 확인한다.

## 실험 회차와 seed

`--repeat-index`와 `--repeat-count`로 현재 회차와 계획된 총 반복 횟수를 지정한다. 기본값은 둘 다 1이다. 명령 한 번은 한 회차를 실행한다. 이어 실행은 해당 회차의 재개 기준을 적용한다. [공식 실행 재개](#공식-실행-재개)

```powershell
python scripts/run_benchmark.py --task nlu --provider gemini --max-cases 3 --max-total-cost 0.05 --repeat-index 2 --repeat-count 3 --seed 42
```

회차와 seed는 배치의 `run_manifest.json`과 `summary.json`의 `reproducibility`에 저장한다. 한 문항 CLI와 GUI 보고서에는 회차 1/1을 기록한다. `sampling_seed`에는 요청한 값(`requested`), 공급자에 적용하도록 설정한 값(`value`), 상태(`status`)가 들어간다. 이어 실행에는 기존 회차·반복 횟수·seed 설정을 사용한다. 정답 대체 실험은 기준 실행의 회차와 seed를 가져온다.

Gemini와 vLLM의 생성 요청에는 seed를 보낼 수 있다. 상태 `configured`는 요청에 보낼 값이 설정됐음을 뜻한다. 고정값 없이 실행하면 `provider_default`를 기록한다. vLLM의 `-1`도 이 상태로 기록한다. [Gemini GenerationConfig](https://ai.google.dev/api/generate-content#generationconfig) · [vLLM ChatCompletionRequest](https://docs.vllm.ai/en/stable/api/vllm/entrypoints/openai/chat_completion/protocol/#vllm.entrypoints.openai.chat_completion.protocol.ChatCompletionRequest)

OpenAI Responses와 Claude Messages에는 `unsupported`를 기록한다. 지정한 값은 `requested`에서 확인할 수 있다. [OpenAI Responses](https://developers.openai.com/api/reference/resources/responses/methods/create) · [Claude Messages](https://platform.claude.com/docs/en/api/messages/create)

## 단계 연결형 E2E

```powershell
python scripts/run_benchmark.py --task staged-e2e --provider anthropic --max-cases 3 --estimate-cost
python scripts/run_benchmark.py --task staged-e2e --provider anthropic --nlu-stage initial --max-cases 3 --max-total-cost 0.05
```

NLU는 주문 Q로 L을 만들고, Reasoning은 생성 L과 메뉴로 A를 만든다. Planning은 생성 A, 초기 S와 도구 명세로 T를 만든다. 세 호출은 각각 새 대화에서 시작한다. 주방은 생성 T를 초기 S의 복사본에서 재생하며, 실행이 완료되고 모든 피자가 제출되고 최종 결과가 참조 A를 충족하면 통과한다. 문항 실행에는 Q, 초기 S와 참조 A가 필요하다. 참조 L, T, E는 모델 입력에서 제외한다.

`--nlu-stage initial`은 처음 주문만 제공하는 기본 조건이다. `--nlu-stage clarified`는 NLU에 처음 주문과 재확인 문장을 함께 제공한다. 문항당 생성 요청은 최대 세 번이며 `--max-requests`, `--max-seconds`, `--max-cost`, `--max-total-cost`를 적용한다. 주방 재생에는 `--max-tools`를 적용한다. `--estimate-cost`는 초안의 길이로 로컬에서 추정한다. L 초안이 없으면 기본 한 판의 주문서 길이로, 참조 T가 없으면 T 출력 1,000토큰을 가정한다.

문항 JSON의 `stages`에는 단계별 `response_text`, `raw_reply`, `normalized_answer`와 사용량이 들어간다. 형식 오류나 API 오류로 중단되면 완료한 단계와 `failed_stage`를 저장한다. 계획 재생 뒤에는 `execution`, `replay_failure`, `submitted`, `score`가 기록된다. `summary.json`은 최초 주문 또는 재확인 조건, 평가 버전 `staged-e2e-v1`, 단계별 중단 건수를 집계한다. 결과를 `scripts/analyze_failures.py`에 넘겨 문항별 판정과 중단 지점을 볼 수 있다.

결과 디렉터리의 `staged_e2e_*/`에 저장한다. `--output-dir`과 `--resume`을 지원한다. 같은 설정으로 이어 실행하면 완료한 문항은 보존하고, 재시도 대상은 처음 NLU부터 다시 실행한다. 통제 지문에는 입력 조건과 각 단계의 프롬프트 버전을 기록한다.

## 정답 대체 실험

```powershell
python scripts/run_benchmark.py --task staged-e2e --provider anthropic --cases en100_001 --output-dir results/baseline
python scripts/run_benchmark.py --task staged-e2e --provider anthropic --cases en100_001 --baseline results/baseline --replace-stage a --output-dir results/replace-a
```

기준 실행과 같은 코드, 문항과 순서, `--nlu-stage`, 모델 설정, 문항별 요청·도구·시간·비용 한도를 사용한다. `--replace-stage`는 L, A, T 중 하나를 고른다. L 대체는 같은 NLU 입력 조건의 참조 L을 Reasoning에 주고 A와 T를 생성한다. A 대체는 기준 L을 보존하고 참조 A로 T를 생성한다. T 대체는 기준 L과 A를 보존한 채 참조 T를 로컬 주방에서 재생한다. T 대체는 모델 호출 0회이며 기준 실행의 서비스 설정을 가져온다. `--estimate-cost`는 대체 이후의 생성 요청만 추정한다.

기준 실행에 선택 단계보다 앞선 유효 출력과 문항 판정이 있어야 한다. 선택 단계의 형식 오류는 해당 값의 대체로 재시험할 수 있다. 앞선 형식 오류로 선택 단계에 도달하지 못하거나 기준 실행이 모델 거절로 끝나면 `ineligible`로 기록한다. 대체 실행에서 모델이 거절하면 `unpaired`로 기록한다. 두 실행에서 판정까지 마친 문항만 성공률 차이의 분모에 넣는다. 형식 오류와 정상 채점에서 나온 실패는 판정에 포함한다.

`substitution_comparison.json`에는 짝을 이룬 문항 수, 기준과 대체의 통과 수, 실패에서 통과로 바뀐 수와 그 반대, 성공률 차이(%p)를 저장한다. 문항 JSON의 `stages`에 `source`로 기준 결과 재사용, 참조 대체, 모델 생성 여부를 남긴다. 이어 실행 시 같은 기준 결과인지 지문으로 확인한다. `scripts/analyze_failures.py`에 기준 폴더와 대체 폴더를 함께 지정하면 HTML에서 문항별로 볼 수 있다.

## 독립 Reasoning 평가

문항마다 재확인까지 반영한 참조 L과 공통 메뉴를 한 번 보내 제작 조건 A를 받는다. 공식 데이터의 참조 L은 숙련자·입문자 컨센서스를 반영했다. 모델은 도구 없이 JSON으로 답하고, 채점에는 참조 A를 사용한다.

```powershell
python scripts/run_benchmark.py --task reasoning --provider anthropic --max-cases 3 --estimate-cost
python scripts/run_benchmark.py --task reasoning --provider anthropic --max-cases 3
```

`--cases`로 문항을 고르거나 `--max-cases 100`으로 전체 문항을 실행할 수 있다. `--data`로 받은 문항에는 유효한 `linguistics.clarified`와 `answer`가 필요하다. `--estimate-cost`는 프롬프트와 참조 답의 글자 수를 로컬에서 계산한다. 보수 추정에는 문항당 출력 400토큰을 더한다. 이 모드의 비용 추정에는 API 키가 필요하지 않다. 한 요청의 제한 시간은 `--request-timeout`과 `--max-seconds` 중 작은 값이다.

### 응답 규약과 채점

- JSON 객체 하나를 답한다. 응답 전체를 감싼 JSON 코드 블록도 읽는다. 한 주문은 `pizza_count`와 `pizzas`를 갖고, 대안이 있으면 `alternatives`에 완전한 주문을 모두 넣는다. 판수는 양의 정수이며 각 주문의 `pizzas` 길이와 같아야 한다. `sauce_placement`는 소스 ID별 영역을 적는 객체이고 `cheese_placement`는 영역 하나를 적는 문자열이다.
- `reasoning-a-v2`은 형식을 검사한 다음 `l_to_a.same_answer`로 비교한다. 소스·토핑 목록, 피자, 대안 순서의 차이를 허용한다. `allow_half_swap`가 참이면 피자 전체의 좌우를 함께 바꾼 답도 인정한다. 정규화 후 조건이 달라지면 조건 불일치로 기록한다.
- 문항 JSON에는 `response_text`, `raw_reply`, JSON으로 읽은 `normalized_answer`, `score`를 저장한다. `score.status`는 `passed`, `format_error`, `condition_mismatch` 중 하나이며 오류 설명과 조건 차이를 함께 기록한다. API 오류는 실행 종료 이유에 기록한다.
- `summary.json`은 전체 시도 기준 성공률, 응답 형식이 유효한 문항의 성공률, 형식 오류율을 기록한다. 전체 시도에는 형식 오류도 포함되고, 형식 오류율의 분모는 응답을 받은 문항 수다.

결과 디렉터리의 `reasoning_*/`에 저장한다. `--output-dir`로 위치를 지정할 수 있다. 문항별 JSON과 `summary.json`, `run_manifest.json`, `history/`를 남긴다. 이어 실행하려면 같은 모델·문항·설정으로 `--resume`에 해당 폴더를 전달한다. 응답을 받아 채점한 문항은 판정과 관계없이 보존하고, API 오류나 미실행 문항은 같은 입력으로 다시 시도한다.

## NLU와 Planning 평가

```powershell
python scripts/run_benchmark.py --task nlu --nlu-stage initial --max-cases 3 --estimate-cost
python scripts/run_benchmark.py --task nlu --nlu-stage clarified --max-cases 3
python scripts/run_benchmark.py --task planning --max-cases 3
```

NLU의 기본 조건은 `initial`이다. `clarified`에서는 첫 주문과 재확인 문장을 함께 보내며, 두 조건은 각자의 참조 L로 평가한다. NLU 프롬프트 `nlu-q-form-v3`은 최상위 키가 `pizzas` 하나인 JSON 객체를 요구한다. 배열에는 피자별 옵션과 `sides` 배열을 넣고, 각 영역 객체의 선택지 ID는 불리언 키로 바로 넣는다. 모델이 작성한 주문서를 `linguistics_form.compare`로 비교해 판수와 선택지 차이를 기록한다. NLU 채점 버전은 `nlu-l-v1`이다.

Planning은 참조 A, 초기 S, 제작 도구 명세를 한 번 보낸다. 모델은 `tool`과 `args`를 가진 행동의 JSON 배열을 반환한다. 전체에 놓는 토핑은 좌우 반쪽 모두에 좌표를 둔다. 현재 `mock-kitchen-4` 상태의 복사본에서 순서대로 호출하고 첫 실패의 위치, 그때까지의 실행 기록, 제출과 A 충족을 저장한다. 계획에서 피자를 상자에 담으면 평가기가 제출 상태를 검사한다. 조건을 만족하는 실행 가능한 계획을 허용하며, 채점 버전은 `planning-replay-v2`이다.

`--max-tools`회까지 재생하며 다음 호출이 상한을 넘으면 `tool_limit`으로 멈춘다. `--max-seconds`는 모델 요청과 계획 재생에 적용한다. 다음 요청까지 기다리는 시간이 남은 한도 이상이면 요청을 보내기 전에 `time_limit`으로 중단한다. 두 한도를 문항 결과와 통제 지문에 기록한다.

두 평가의 비용 추정은 Reasoning과 같은 로컬 글자 수 방식이다. 응답 형식 오류는 `format_error`, 조건 불일치는 `condition_mismatch`로 저장한다. Planning은 `execution_error`와 `not_submitted`도 기록한다. 모든 독립 배치는 `--cases`, `--max-cases`, `--output-dir`, `--resume`을 지원한다.

## Tool Use 평가

```powershell
python scripts/run_benchmark.py --task tool-use --max-cases 3 --estimate-cost
python scripts/run_benchmark.py --task tool-use --max-cases 3
```

문항의 참조 T와 초기 S로 도구 세션을 시작한다. 모델이 도구를 호출하지 않은 턴 뒤에는 현재 S를 보낸다. 시작 안내에 참조 계획 수행 후 `finish`로 주문을 전달하는 절차를 명시한다. `finish`를 호출하면 제출과 A 충족, 구체적인 계획 이행을 채점한다. 보고서의 통과 여부는 `evaluation.passed`를 사용한다.

## Computer Use 평가

Windows에서 Tkinter와 Pillow 11.2.1 이상이 필요하다. 배치 동안 같은 제작 전용 Tk 창을 사용하고, 문항이 바뀌면 그 자리에서 주방을 초기화한다. 창 핸들로 1120×790 클라이언트 영역을 캡처한다. 이미지에 대응하는 클릭, 조리대 드래그, 목록 스크롤, 관측만 실행한다. 평가용 SLATE 패널은 일반 게임 창에서 열 수 있다. [Pillow 단일 창 캡처](https://pillow.readthedocs.io/en/stable/reference/ImageGrab.html)

```powershell
python -m pip install "Pillow>=11.2.1"
python scripts/run_benchmark.py --task computer-use --provider openai --max-cases 1 --estimate-cost
python scripts/run_benchmark.py --task computer-use --provider openai --max-cases 1
```

각 요청에는 최신 PNG와 대화의 텍스트 및 호출 기록을 보낸다. Claude는 사고 블록에 서명된 이전 대화에 맞춰 이미 보낸 PNG도 함께 유지한다. 시작 메시지에는 참조 T를 제작 단계로 정리해 제공한다. 창의 전달 버튼을 누르면 결과와 제작 단계 이행을 채점한다. 기록에는 화면 해시와 크기, 호출 좌표, 주방 실행, `evaluation.outcome`과 `evaluation.plan`을 남긴다. 창을 닫으면 배치를 중지한다. [Claude 대화 기록 규칙](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/change-tools-or-instructions)

창 위쪽의 `손님의 주문` 영역에 최초 주문과 재확인 발화를 문항 시작부터 함께 표시한다. 모델은 관찰자가 보는 주방 화면과 같은 PNG를 받는다. 제작과 제출은 참조 T로 정리한 제작 단계를 따른다.

주문 문장이 화면에 들어가지 않는 긴 커스텀 문항은 글자를 작게 표시한다. 그래도 긴 문장은 말줄임표로 줄이고 문항 결과의 `screen_words.shortened`에 기록한다.

이 화면 입력은 실행 매니페스트에 `pizza-screen-v2`로 기록한다. 주문 영역에 제작 안내만 보이던 `pizza-screen-v1` 실행은 그 실행의 소스 해시와 같은 커밋 `4f02428`의 코드와 같은 설정으로만 재개할 수 있다. 개발 중 모델 화면에서 주문 문장을 가렸던 코드는 커밋되지 않았고 그 코드로 실행한 기록도 없다. `pizza-screen-v2`는 통제 지문이 달라 이전 실행을 이어 가지 않고 새 결과 폴더에서 시작한다.

이미지 입력과 함수 호출을 함께 지원하는 모델을 선택한다. 로컬 vLLM에는 `--provider vllm --model MODEL_ID --base-url SERVER/v1`을 지정하고, 서버에서도 해당 멀티모달 모델의 함수 호출을 활성화한다. Gemini 함수 결과 이미지에는 Gemini 3 이상이 필요하다. [vLLM 이미지 입력](https://docs.vllm.ai/en/stable/features/multimodal_inputs/) · [Gemini 멀티모달 함수 응답](https://ai.google.dev/gemini-api/docs/function-calling#multimodal)

비용 추정은 로컬에서 요청 한도와 이미지 1장당 가정한 토큰 수를 적용한다. Claude는 함께 전송한 이전 이미지까지 계산한다. 결과에는 추정 가정을 기록한다. 모의 응답으로 공급자별 요청 형식을 검증했고, Claude Haiku 5.5의 실제 응답으로 연속 화면 관측과 Tk 주방 조작 및 전달을 확인했다.

## 문항별 실패 분석

```powershell
python scripts/analyze_failures.py results/nlu_initial_실행폴더 results/planning_실행폴더 results/run_실행폴더
```

입력마다 배치 폴더, `summary.json`, 단일 문항 결과 JSON을 사용할 수 있다. 결과는 문항 ID로 연결하고 각 실행의 통과 여부와 형식 오류, 조건 차이, 계획 재생 오류, 도구 오류를 펼쳐볼 수 있다. 모델 API가 돌려준 응답 종료 사유를 함께 표시하므로 출력 한도에 걸린 응답을 확인할 수 있다. 완료한 문항의 중간 도구 오류도 남긴다. 사용한 입력 경로와 통제 지문은 `failure_analysis.json`에 기록한다. HTML의 원본 링크는 문항별 기록을 연다.

단계별 보고서는 같은 문항에서 실패 원인 후보를 검토하는 데 쓴다.

## 통제 지문과 실행 비교

배치마다 두 지문을 기록한다.

| 지문 | 포함하는 것 | 쓰임 |
| --- | --- | --- |
| `control_fingerprint` | 프롬프트 형식, CLI 프로토콜 버전, 규칙 문서 사용 여부, 도구 정의, 주방과 채점, 메뉴, 실행기 소스, 데이터, 요청과 도구와 시간과 비용 한도 | 비교할 실행끼리 같아야 하는 실험 조건 |
| `service_fingerprint` | 서비스, API 종류, 어댑터 소스, 출력 한도·effort 같은 생성 설정, 요청 간격·제한 시간 | 같은 실행을 이어 갈 때 같아야 하는 서비스 설정 |

이어 실행은 두 지문이 모두 같아야 한다. 실행 비교는 `control_fingerprint`가 같으면 공통 완료 성공률을 산출하고, 서비스 설정이 서로 다르면 그 사실을 경고로 표시한다. main은 서비스의 API 종류까지 하나의 지문에 넣어 서로 다른 서비스의 실행을 비교할 수 없었다. 서비스 설정을 실험 조건과 분리하되 숨기지 않는 쪽으로 정리한 것이다.

소스 해시는 BOM을 빼고 줄바꿈을 LF로 맞춘 내용으로 계산한다. 체크아웃 방식에 따라 CRLF가 되거나 BOM이 붙어도 같은 코드면 지문이 같다.

직접 E2E와 Tool Use는 실행에 적용되는 초기 `ready` 이벤트도 해시로 기록한다. 기본 초기 상태를 쓰는 문항에서는 실제 오븐 설정이 달라지면 통제 지문도 달라진다. 개선 이전 실행은 저장된 보고서에서 열람할 수 있다. 새 통제 지문으로 실험하려면 새 결과 폴더를 사용한다.

```powershell
python scripts/compare_runs.py results/run_a results/run_b
```

비교는 저장된 결과만 읽고 API를 호출하지 않는다. 비교 보고서에는 실행별 누적 추정 비용을 표시한다. 시도 기준 성공률의 분모는 실행을 시도한 문항 수다. 미실행 문항과 대체 조건 미충족 문항은 각각 건수를 표시한다.

## 검증

```powershell
python -m unittest discover -s tests
```

`tests/test_ai_runner.py`와 `tests/test_batch_engine.py`는 네트워크 없이 서비스별 요청 형식, 사고 내용의 재전송과 요약 추출, 응답 해석, 키 비노출, 비용 한도, 공개용 S, 이어 실행, 통제 지문과 비교를 검사한다. `tests/test_game_panels.py`는 화면의 모델 실행, 전체 문항 실행, SLATE 데이터 창, 채점 결과 창을 검사한다. 모의 응답은 실행기 검증용이며 모델 성능이 아니다.
