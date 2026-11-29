# Data, Tech 인수인계

이 프로젝트는 고객의 피자 주문을 읽고, 제작 조건을 정하고, 계획을 세워 실제로 만드는 과정에서 LLM의 능력을 평가한다. Data 파트는 어떤 주문에 무엇을 정답으로 인정할지 정한다. Tech 파트는 그 주문을 모델에게 주고 결과를 채점하는 프로그램을 만든다. 아래 내용은 2026-11-29 기준이다.

## Data 파트

### 영어 100문항

평가 표본은 [영어 100문항](../data/english100/benchmark_cases.jsonl)이다. [위키 자료](../data/wiki/README.md)의 일반 주문(고정, 이름 붙은, 범주 레시피) 가운데 이 주방에서 만들 수 있는 주문을 구조 난이도 하 33, 중 33, 상 34로 뽑았다. 위키 레시피 하나에서 주문 하나만 뽑았고, 문항 번호는 구조 난이도를 번갈아 붙였다. 문항마다 다음 내용이 같은 ID로 연결돼 있다.

- Q: 위키에 있는 최초 주문과 "네?"를 눌렀을 때 나오는 재확인 문장
- S: 모든 문항에 같은 초기 주방 상태(일반, 밀 도우, 토마토, 페스토 소스, 치즈, 토핑 28종, 각 100개)
- L: 최초 주문만 읽은 주문서와 재확인까지 읽은 주문서
- A: 최종 제작 요구조건
- T, E: A를 만족하는 참조 계획과 그 계획을 실제로 실행한 기록

A는 주문의 위키 레시피에 주문이 요구한 커팅과 두 번 굽기를 더한 것이며, 문항의 `source`에 위키 위치와 레시피 표기를 남겼다. 위키 레시피가 메뉴나 주문 내용과 어긋나는 주문 9개는 뽑지 않았고, 이유는 `selection.json`에 있다. 위키의 현재 주문 목록에 없는 이벤트 토핑(삼겹살, 감자, 장미 꽃잎, 두부)은 쓰지 않는다. 문항을 다시 뽑으려면 `scripts/select_english100.py`를, A나 검수 기록을 고친 뒤에는 `python -m pizzabench.english100`을 실행한다.

문항의 `question.difficulty`에는 A에서 계산한 구조 난이도와 팀원이 고를 이해 난이도(첫 말, 다시 들은 뒤)가 함께 저장된다. 이해 난이도 비율이 크게 치우치면 같은 구조 난이도의 예비 주문으로 문항을 바꿔 조정하며, 방법은 [L 주문서 형식](linguistics_form.md)의 난이도 절에 있다.

### L 주문서와 Ground Truth

L은 모든 문항이 함께 쓰는 객관식 주문서다. 형식과 작성 규칙은 [L 주문서 형식](linguistics_form.md)에 있다. Claude Code가 작성한 L 초안은 `pizzabench/english100_linguistics.py`에 있다. 단계별 평가를 개발하고 검증할 때 이 데이터를 참조한다. 두 팀원이 작성 도구로 50문항씩 나누어 주문서를 작성하고, 초안과 비교해 Ground Truth를 정한다. 팀원은 각 문항에서 첫 말만 들었을 때와 다시 들은 뒤의 이해 난이도도 하, 중, 상으로 고른다.

### 메뉴

손님은 "Hawaiian"처럼 레시피 이름으로, 또는 "냄새가 강한 토핑 전부"처럼 범주로 주문한다. 이름 붙은 피자 20종의 구성과 토핑 범주 15종은 [메뉴](../data/menu.json)에 있다. 이름 붙은 피자는 위키의 [Recipe Book](https://good-pizza-great-pizza.fandom.com/wiki/Recipe_Book)을, 범주는 위키 주문 목록의 범주 주문(All Meats, Fruit Pizza, Smelly Toppings 등)을 따른다. 메뉴는 환경의 일부로 모든 모델과 사람에게 같은 내용으로 제공한다. CLI는 ready 이벤트에, Reasoning과 E2E의 Task 입력에는 `menu` 필드로, GUI는 메뉴판 창으로 보여 준다.

## Tech 파트

### 제작 환경과 채점

GUI(`python -m pizzabench.game`)와 CLI(`python -m pizzabench.game_cli`)는 같은 `Kitchen`(`mock-kitchen-4`)을 사용한다. 소스와 치즈는 격자 칸으로, 토핑은 좌표로 기록하고, 모델과 사람에게는 영역별 도포율을 보여 준다. 사용법은 [모의 게임 안내](mock_game.md)와 [CLI 안내](tool_use_cli.md)에 있다.

채점은 문항별 통과와 실패다. 최종 피자가 A를 만족하는지 보고, 참조 계획을 준 Tool Use에서는 그 계획을 이행했는지도 본다. 점수형 보조 지표는 두지 않고, 실패한 문항은 오류 목록과 실행 진단으로 원인을 분석한다. 기준은 [실행 채점](execution_scoring.md)에 있다.

### 모델 실행

모델은 지시문 없이 CLI의 ready 이벤트(주문, 상태, 메뉴)와 도구 명세만 받고 스스로 주문을 처리한다. Gemini, OpenAI, Anthropic API와 vLLM으로 띄운 로컬 모델을 지원한다. GUI의 AI 막대에서 한 문항 또는 100문항 전체를 실행하고, `scripts/run_benchmark.py`로 같은 일괄 실행을 명령행에서 할 수 있다. 실행 전에 비용을 추정하고, 실행마다 통제변수 지문을 저장해 같은 조건의 실행끼리만 비교한다. 자세한 내용은 [모델 실행](model_runs.md)에 있다.

독립 Reasoning은 `--task reasoning`으로 실행한다. 재확인까지 반영한 참조 L과 메뉴를 입력으로 받아 A를 한 번 생성한다. 생성된 A의 형식과 조건을 검사하고 문항별 응답, 조건 차이, 형식 오류와 집계를 JSON으로 저장한다. [Reasoning 실행과 채점](model_runs.md#독립-reasoning-평가)

독립 NLU는 최초 주문과 재확인까지 본 주문을 별도로 채점한다. Planning은 후보 행동 계획을 초기 주방에서 재생해 첫 실행 오류와 최종 조건을 기록한다. Tool Use는 참조 호출 이행을, Computer Use는 제작 전용 Tk 창의 제스처로 수행한 제작 단계를 채점한다. 저장된 실행은 문항 ID별로 모아 실패 근거를 볼 수 있다. [독립 평가와 실패 분석](model_runs.md#nlu와-planning-평가)

단계 연결형 E2E는 모델이 생성한 L과 A를 다음 호출에 이어 주고, 생성한 T를 로컬 주방에서 재생한다. Q와 초기 S로 실행하며 최종 채점에 참조 A를 사용한다. 문항별로 각 단계의 응답과 중단 지점을 저장한다. [단계 연결형 E2E](model_runs.md#단계-연결형-e2e)

정답 대체 실험은 저장된 단계 연결형 E2E를 기준으로 L, A, T 중 하나를 참조값으로 바꾼다. 앞 단계 출력을 재사용하고, 같은 문항의 통과 변화와 회복·악화 건수를 집계한다. [정답 대체 실험](model_runs.md#정답-대체-실험)

### 공식 평가 준비

개발과 파일럿에서는 주문과 위키 레시피로 작성한 현재 A를 사용한다. Planning, Tool Use, Computer Use와 두 E2E 모드는 L 작성 결과를 기다리지 않고 검증할 수 있다. 독립 NLU와 Reasoning은 개발용 L 초안을 쓴다.

팀원 검수가 끝나면 `scripts/compare_linguistics.py`로 L 초안과 작성 결과를 비교해 확정하고, 주문·재확인 문장·위키 레시피와 대조해 A도 확인한다. `--write-difficulty`로 합의한 이해 난이도를 저장한다. 비율을 조정하려면 검수할 예비 주문으로 문항을 교체한다. 이전 도구의 결과는 실제 배포본과 대조해 같은 주문에 연결한다. [작성 결과와 승인 절차](linguistics_form.md#초안과-ground-truth)

L/A 승인과 데이터 재생성을 마치면 `--official`로 공식 평가를 시작한다. 모델 요청 전에 선택한 문항의 승인 상태와 파생 파일을 확인하며, 실행 결과에 실제 승인 범위를 저장한다. vLLM은 실험에 사용할 서버 주소와 모델 ID를 연결한 뒤 한 문항에서 확인한다. [공식 평가 시작 순서](model_runs.md#공식-평가-시작-순서)

## 작업을 시작할 때

Python 3.10 이상과 Tkinter가 필요하다. 저장소 루트에서 다음 명령으로 테스트와 데이터를 확인한다.

```powershell
python -m unittest discover -s tests
python -m pizzabench.game_cli --list-cases
```

Q·A·검수 기록을 수정했으면 `python -m pizzabench.english100`으로 영어 100문항의 파생 파일을 갱신한다. [데이터 파일 안내](../data/README.md)

| 작업 | 실행 경로와 코드 |
| --- | --- |
| 주방과 채점 | `pizzabench/kitchen.py`, `game.py`, `game_cli.py`에서 상태와 도구를 다루고, `grading.py`, `execution_eval.py`에서 조건과 계획 이행을 확인한다 |
| 모델 평가 | `scripts/run_benchmark.py`에서 시작한다. `pizzabench/batch_engine.py`가 시도 이력을 관리하고, `ai_runner.py`, `providers.py`가 모델 요청을 처리한다 |
| 단계별 평가 | `pizzabench/nlu.py`, `reasoning.py`, `planning.py`, `computer_use.py`에 각 실행 규칙이 있으며, `staged_e2e.py`, `reference_substitution.py`가 단계 연결과 대체 조건을 다룬다 |
| 검수와 결과 분석 | `scripts/build_l_annotator.py`, `compare_linguistics.py`가 L 검수를 지원한다. `scripts/analyze_failures.py`, `compare_runs.py`는 저장된 평가 결과를 분석한다 |

L 작성 도구의 배포물은 `dist/`에, 모델 실행 결과와 보고서는 컴퓨터별로 설정한 결과 디렉터리에 둔다. [결과 디렉터리](model_runs.md#실행-결과-디렉터리)

현재 영어 100문항은 토핑 위치를 좌표로 받는 `mock-kitchen-4`에서 실행한다. `pizzabench/environment.py`에서 기본 재료 목록과 공통 도구 오류를 가져온다. 토핑 개수와 영역을 받는 기존 `PizzaEnvironment` `0.2` 구현, 샘플 10건과 JSON 예시는 [legacy](../legacy/README.md)에 있다. 회귀 테스트에서 이전 기록이 그대로 재생되는지 확인한다.

기능별 작업 브랜치에서 진행하고, 공유하는 필드나 채점 의미를 바꿀 때는 관련 문서와 테스트를 함께 갱신한다.
