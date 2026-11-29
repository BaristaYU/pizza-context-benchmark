# 이전 구현과 자료

현재 영어 100문항과 평가 실행 경로는 [프로젝트 현황](../docs/project_status.md)에 있습니다.

| 보관 자료 | 내용 |
| --- | --- |
| [pizza_environment_0_2.py](pizza_environment_0_2.py) | 재료 개수와 영역을 받던 주방. 기존 `PizzaEnvironment`와 `replay` import로 재생 가능 |
| [data/samples/](data/samples) | 이전 환경의 주문 원문 10건과 참조 계획·실행 기록 |
| [schemas/](schemas) | 이전 Q-SLATE 샘플에서 뽑은 JSON 예시 7개 |
| [0.2 데이터 구조](docs/schema_rules.md) | 이전 상태·도구·주문 분석 형식 |
| [초기 L/A 설계](docs/linguistics_answer_design.md) | 객관식 주문서를 채택하기 전에 검토한 L 형식과 채점 방법 |
| [로컬 Computer Use 후보](configs/computer_use_models.json) | 로컬 화면 모델 후보와 당시 모델 카드 기록 |

회귀 테스트에서 0.2 샘플을 재생하고 JSON 예시와 기록을 대조합니다. 현재 주방과 모델 입력은 [Q-SLATE 데이터 구조](../docs/schema_rules.md)에 있습니다.
