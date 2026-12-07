# vLLM 실험 시작 안내

이 안내서는 PizzaBench 러너를 실행하는 팀원과 Codex용이다. 영어 100문항의 L은 숙련자(피자 게임 경험 많음)와 입문자(피자 게임 경험 적음)의 컨센서스를 반영했다. 공식 데이터의 버전은 `english100-v3`, 주방은 `mock-kitchen-4`다. 실험 기록에는 실제 실행 커밋과 데이터 해시를 남긴다. [작업 인수인계](../HANDOFF.md) · [L 판정 근거](annotation_consensus.md) · [보고서 양식](experiment_report_template.md)

## 데이터 확인

받은 실험 브랜치를 체크아웃하고 저장소 루트에서 실행한다. [데이터 매니페스트](../data/english100/manifest.json)의 승인 문항 수와 [참조 재생 결과](../data/english100/validation.json)의 통과 수가 각각 100인지 확인한다. 평가 입력은 러너가 `data/english100/benchmark_cases.jsonl`에서 읽으며, `--official`은 모델 요청 전에 선택 문항의 L/A 승인 상태와 파생 파일의 일관성을 검사한다. 비교할 모델과 회차에는 같은 문항 및 버전을 사용한다.

```text
git rev-parse HEAD
python -m unittest discover -s tests
```

전체 공개 비교는 동일한 100문항으로 진행한다. 최초 주문의 `en100_043`은 판수는 알 수 있고 토핑은 재확인에서 확정되는 문항이다. 최초 NLU 결과를 해석할 때 이 문항을 명시하며, 별도 분석을 한다면 모든 모델에서 같은 문항을 빼고 분모를 적는다. [문항 판정과 표현 범위](annotation_consensus.md#2-4-1-43번에서-한-판만-확정할-수-있었던-이유)

## 서버와 러너 연결

- GPU 서버 담당자는 vLLM을 시작하고 러너가 접근할 OpenAI 호환 `/v1` 주소와 실제 모델 ID를 기록한다. 모델 가중치의 리비전, 양자화 방식, GPU, vLLM 버전, 채팅 템플릿, 컨텍스트 길이와 모델별 생성 설정도 함께 기록한다.
- 인증이 필요한 서버는 러너의 환경변수 `VLLM_API_KEY` 또는 로컬 `configs/api_keys.local.json`의 `pizza_vllm_api`를 사용한다. 인증이 없는 서버에서는 해당 키를 비워 둔다. [로컬 키 설정](../configs/README.md#키-파일)
- 직접 E2E·Tool Use·Computer Use를 실행할 때는 서버의 자동 도구 호출과 모델에 맞는 도구 파서를 확인한다. Computer Use에는 이미지와 도구 호출을 함께 처리하는 모델과 Tkinter·Pillow가 있는 Windows 러너가 필요하다. [vLLM 도구 호출](https://docs.vllm.ai/en/stable/features/tool_calling/) · [화면 조작 요구사항](model_runs.md#computer-use-평가)

아래 명령의 `127.0.0.1:8000`을 러너에서 접근 가능한 주소로 바꾼다. 모델 ID는 모델 목록에서 확인한 값을 `MODEL_ID`에 그대로 넣는다. 첫 명령은 모델 목록만 조회한다.

```text
python -m pizzabench.game_cli --list-models --ai-provider vllm --base-url http://127.0.0.1:8000/v1
python scripts/run_benchmark.py --official --task nlu --nlu-stage initial --provider vllm --model MODEL_ID --base-url http://127.0.0.1:8000/v1 --cases en100_007
```

결과 폴더의 `run_manifest.json`에서 `provider`, 모델 ID, 데이터 버전, `data.official`을 확인한다. `summary.json`과 문항 JSON에서 모델 응답이 기록되고 채점까지 이어졌는지 본다. 연결 오류, 형식 오류, 내용 불일치는 각각 종료 사유와 채점 상태에서 확인한다. 첫 예비 실행도 본 실험과 구분해 기록한다.

## 평가 실행

팀이 정한 평가를 먼저 한 문항으로 확인하고 본 실행으로 확대한다. 주문 이해와 단계 연결형 E2E의 재확인 제공 조건은 `--nlu-stage initial` 또는 `--nlu-stage clarified`로 선택한다. `clarified`에서는 첫 주문과 재확인 문장을 모두 제공한다. 직접 E2E에서는 모델이 재확인을 요청할 때 추가 발화가 공개된다. [평가 종류와 통과 기준](experiment_report_template.md#3-3-평가-종류와-통과-기준)

```text
python scripts/run_benchmark.py --official --task reasoning --provider vllm --model MODEL_ID --base-url http://127.0.0.1:8000/v1 --cases en100_007
python scripts/run_benchmark.py --official --task staged-e2e --nlu-stage clarified --provider vllm --model MODEL_ID --base-url http://127.0.0.1:8000/v1 --cases en100_007
python scripts/run_benchmark.py --official --task tool-use --provider vllm --model MODEL_ID --base-url http://127.0.0.1:8000/v1 --cases en100_007
```

Reasoning은 확정한 재확인 L을 읽는다. 단계 연결형 E2E는 모델이 작성한 L과 A를 이어서 T를 생성하고, T를 러너의 주방에서 재생한다. Tool Use는 참조 계획을 입력으로 주므로 모델의 도구 호출과 후속 관측이 이어지는지 확인하는 데 쓴다. 서버에는 러너가 보내는 평가별 입력만 제공한다. 정답 파일과 실행 기록은 러너 쪽에 보관한다.

영어 100문항 전체의 실행 예는 다음과 같다. 다른 평가에 적용할 때는 평가 이름과 해당하는 입력 조건만 바꾸고, 프론티어 API 실험과 비교할 요청·도구·시간 한도와 문항 순서 및 회차를 팀의 계획에 맞춘다.

```text
python scripts/run_benchmark.py --official --task nlu --nlu-stage initial --provider vllm --model MODEL_ID --base-url http://127.0.0.1:8000/v1 --max-cases 100
```

- 같은 회차를 복구할 때는 같은 모델·문항·설정으로 `--resume`에 실행 폴더를 지정한다. 새 조건 또는 새 회차는 새 폴더에 저장한다. [공식 실행 재개](model_runs.md#공식-실행-재개)
- 본 실행을 반복하면 `--repeat-index`, `--repeat-count`와 팀에서 정한 `--seed`를 기록한다. 실제로 적용된 값과 지원 여부는 실행 기록에서 확인한다. [반복과 seed](model_runs.md#실험-회차와-seed)
- 실험 결과 디렉터리에는 실행별 `run_manifest.json`, `summary.json`, 문항별 JSON과 시도 이력을 보관한다. `scripts/analyze_failures.py`로 실패를 분석하고, 같은 통제 조건에서 완료된 공통 문항은 `scripts/compare_runs.py`로 비교한다. 비용과 실행 시간의 측정 방식도 보고서에 적는다. [실행 결과 디렉터리](model_runs.md#실행-결과-디렉터리) · [실패 분석](model_runs.md#문항별-실패-분석)
