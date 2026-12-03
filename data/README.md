# 데이터 파일 안내

## 영어 100문항

공식 평가 데이터 `english100-v3`에는 L과 A가 승인된 주문 100문항이 들어 있다. 같은 ID(`en100_001`부터 `en100_100`)로 Q, S, L, A, T, E가 연결돼 있다. [승인 매니페스트](english100/manifest.json) · [vLLM 실행](../docs/vllm_experiment.md)

| 파일 | 내용 |
| --- | --- |
| `english100/benchmark_cases.jsonl` | 문항별 Q, S, L, A, T, E, 위키 출처(`source`), 검수 기록, 구조 난이도와 이해 난이도 |
| `english100/questions.jsonl` | Q 100건 |
| `english100/inputs/*.jsonl` | 단계별 Task가 모델에게 주는 입력. 파일마다 100줄 |
| `english100/validation.json` | 참조 실행 결과 요약 |
| `english100/manifest.json` | 데이터 버전, 승인 상태와 승인 수, 환경 버전, 참조 기본값 |
| `english100/selection.json` | 문항을 뽑은 규칙, 구조 난이도별 후보 수, 제외한 위키 주문과 이유, 교체에 쓸 예비 주문 |
| `english100/l_annotations/` | 숙련자·입문자 역할명으로 공개한 독립 L 작성본과 최종 컨센서스. 두 단계의 주문서와 이해 난이도, 주문 식별값을 담은 v3 결과 파일 |
| `wiki/gpgp_wiki_orders.json` | 위키의 주문 목록과 Recipe Book. 문항 선정과 정답의 원본([안내](wiki/README.md)) |
| `menu.json` | 이름 붙은 피자 20종의 구성과 토핑 범주 15종. 위키를 따르며, 모델과 사람에게 같은 메뉴로 제공 |

`scripts/select_english100.py`가 위키 데이터에서 Q와 출처, 초기 A를 뽑는다. `benchmark_cases.jsonl`의 `linguistics`, `answer`, `review`에 팀이 합의한 값과 승인 상태를 기록하고 `python -m pizzabench.english100`으로 T와 E, Task 입력 등 파생 파일을 갱신한다. 테스트가 저장된 파일과 다시 만든 파일을 대조한다. [L/A 승인 반영](../docs/linguistics_form.md#합의한-l과-a-저장)

모델 배치는 `benchmark_cases.jsonl`을 입력으로 쓴다. 어노테이터 결과 파일은 L과 이해 난이도의 검수 근거로 보관한다. [컨센서스 산출 과정과 문항별 판정](../docs/annotation_consensus.md)

이전 환경 `0.2`의 10문항과 JSON 예시는 회귀 테스트용으로 [legacy](../legacy/README.md)에 있다.
