# Pizza Context Benchmark 작업 인수인계

영어 100문항의 공식 데이터 `english100-v3`에 숙련자·입문자 컨센서스 L과 이해 난이도를 반영했다. L/A 승인 100건과 참조 주방 재생 100건을 확인했다. vLLM 담당자는 서버 주소와 모델 ID를 받아 [vLLM 실험 시작 안내](docs/vllm_experiment.md)부터 진행한다. 프론티어 API 실험과 vLLM 실험은 [공통 보고서 양식](docs/experiment_report_template.md)을 사용한다.

## 현재 구현과 데이터

- GUI와 CLI는 같은 좌표 기반 주방 `mock-kitchen-4`를 사용한다. E2E 주문 처리와 참조 계획을 주는 독립 Tool Use는 실행할 수 있다. 모델 배치는 `scripts/run_benchmark.py`에서 시작한다.
- 독립 Reasoning은 `python scripts/run_benchmark.py --task reasoning`으로 실행한다. 재확인까지 반영한 참조 L과 공통 메뉴로 A를 생성한다. 문항별 응답과 형식 오류, 조건 차이는 문항 JSON에, 집계는 `summary.json`에 저장한다. [Reasoning 실행](docs/model_runs.md#독립-reasoning-평가)
- [영어 100문항](data/english100/benchmark_cases.jsonl)은 위키 주문에서 뽑았다. 각 문항에 주문 Q, 초기 주방 상태 S, 주문서 L, 제작 요구조건 A, 참조 계획 T, 실행 기록 E가 있다. 메뉴는 [data/menu.json](data/menu.json)에 있다.
- S는 공통 초기 상태다. T와 E는 A에 맞춰 생성하고 주방에서 재생해 검증한다. 공식 평가 전에는 L을 팀원 결과와 대조해 확정하고, A는 주문과 재확인 문장, 위키 레시피를 대조해 확인한다.
- NLU는 `--task nlu --nlu-stage initial` 및 `--nlu-stage clarified`로 두 조건을 실행한다. Planning은 `--task planning`, 고정 참조 계획 실행은 `--task tool-use`로 실행한다. [독립 평가 실행](docs/model_runs.md#nlu와-planning-평가)
- 단계 연결형 E2E는 `--task staged-e2e`로 모델이 작성한 L, A, T를 차례로 연결한다. T는 로컬 주방에서 재생하고 참조 A로 최종 결과를 채점한다. `--nlu-stage`로 처음 주문만 볼지 재확인 문장까지 볼지 정한다. [단계 연결형 E2E](docs/model_runs.md#단계-연결형-e2e)
- 정답 대체 실험은 같은 설정의 단계 연결형 E2E 결과를 `--baseline`에 주고 `--replace-stage l|a|t`로 한 단계를 고른다. 앞 단계의 결과를 재사용하고 짝을 이룬 문항의 통과 변화는 `substitution_comparison.json`에 기록한다. 세 문항의 Haiku 5.5 파일럿에서 기준 실행과 세 대체 조건의 집계를 검증했다. [정답 대체 실험](docs/model_runs.md#정답-대체-실험)
- `--task computer-use`는 배치 동안 Windows 제작 전용 Tk 창을 계속 사용한다. 모델은 최초 주문과 재확인 발화가 함께 표시된 화면과 참조 제작 단계를 받아 클릭·드래그·스크롤을 호출한다. [Computer Use 실행](docs/model_runs.md#computer-use-평가)
- `scripts/analyze_failures.py`에 실행 폴더 또는 문항 JSON을 주면 문항 ID별 판정과 근거를 HTML과 JSON으로 연결한다. [실패 분석 실행](docs/model_runs.md#문항별-실패-분석)
- Claude Haiku 5.5로 개발 데이터에서 NLU, Reasoning과 Planning의 실제 응답 저장 및 채점을 확인했다. NLU 프롬프트에 최상위 `pizzas`와 판별 `sides` 배열의 구조를 명시한 뒤 재확인 조건에서 세 문항을 통과했다. 공식 L의 `en100_014`는 첫 주문의 해산물 범주와 재확인에서 나열한 재료를 함께 기록한다. [컨센서스 판정 근거](docs/annotation_consensus.md)
- Haiku 5.5로 Tool Use, E2E, Computer Use의 조작과 전달까지 확인했다. Tool Use의 후속 관측은 S만 보내고, Claude의 화면 요청은 이전에 전송한 이미지와 사고 블록을 보존한다. `en100_001`의 수정 전 Tool Use는 후속 관측에 주문 문장이 들어가 평가 조건을 위반했다. 수정 후 재시험에서 해당 문항의 계획 이행과 전달을 확인했다.

## 공식 평가 준비

1. 실행 커밋을 기록하고 `data/english100/manifest.json`의 버전이 `english100-v3`, 승인 건수가 100인지 확인한다. `validation.json`에 참조 실행 100건이 기록돼 있다. 다른 팀원과 같은 데이터·문항으로 비교한다. [공식 데이터와 판정 근거](docs/annotation_consensus.md)
2. `python -m unittest discover -s tests`로 입력 규약·주방 재생·결과 저장과 이어 실행을 확인한다. 테스트에는 모의 모델 응답을 사용한다. Computer Use를 평가할 Windows에서는 Tkinter와 Pillow를 설치한다. [Computer Use 요구 사항](docs/model_runs.md#computer-use-평가)
3. vLLM은 서버가 등록한 모델 ID와 `/v1` 주소로 한 문항을 확인한다. 도구 호출이나 화면 입력이 필요한 평가도 본 실행 전 해당 모델 조합에서 확인한다. 프론티어 API 실험은 선택한 문항의 비용을 먼저 추정한다. [vLLM 연결과 예비 실행](docs/vllm_experiment.md) · [API 실행](docs/model_runs.md)
4. `--official`로 입력 데이터의 승인 상태와 파생 파일을 확인하고 회차별로 실행한다. 전체 영어 100문항은 `--max-cases 100`으로 선택한다. `run_manifest.json`과 `summary.json`에서 데이터 버전·승인 범위, 선택·시도·완료 문항 수와 회차·seed를 확인하고, 같은 통제 지문의 실행끼리 비교한다. [공식 평가 시작 순서](docs/model_runs.md#공식-평가-시작-순서) · [실험 회차와 seed](docs/model_runs.md#실험-회차와-seed)

단계별 입력과 채점은 [평가 규칙](docs/benchmark_rules.md)과 [실행 채점](docs/execution_scoring.md)을 참고한다. GUI, 배치, 분석 결과는 `configs/results_dir.local.txt`에 지정한 경로에 저장한다. Git에서 제외되는 저장소의 `results/`를 쓰도록 이 파일에 `results`를 적고, 보고서는 `results/reports/`에 둔다. 설정 파일이 없으면 저장소 옆 `../pizza-benchmark-results/`를 사용한다. [결과 디렉터리](docs/model_runs.md#실행-결과-디렉터리)

## L 검수 도구 배포

새 배포 파일은 `dist/L_annotator_v3.zip`에 둔다. `dist/`는 Git에서 제외된다. 새로 클론했거나 문항이 바뀌었으면 저장소 루트에서 아래 명령으로 다시 만든다.

```powershell
python scripts/build_l_annotator.py --output dist/L_annotator_v3
```

이번 영어 평가의 숙련자·입문자 독립 작성본과 컨센서스는 `data/english100/l_annotations/`에 있다. 새 문항을 작성할 때는 최초 주문·재확인 L과 이해 난이도를 각각 기록한다. v2 파일을 다시 대조할 경우 실제 배포 ZIP을 `--legacy-bundle`로 지정한다. [작성과 검수 절차](docs/linguistics_form.md#초안과-ground-truth)

## 확인 명령

Python 3.10 이상을 사용한다. GUI와 L 작성 도구에는 Tkinter가 필요하다. 아래 명령은 저장소 루트에서 실행한다.

```powershell
python -m pizzabench.game_cli --list-cases
python -m pizzabench.game --headless --case practice_olive --plan examples/mock_game_olive.json
python -m unittest discover -s tests
```

API 키는 Git에서 제외되는 `configs/api_keys.local.json`에서 읽는다. 실제 모델 실행 전에는 비용을 추정한다. 이전 환경과 설계 자료는 [legacy](legacy/README.md)에 있다. [모델 실행과 결과 위치](docs/model_runs.md)
