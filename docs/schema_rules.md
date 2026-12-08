# Q-SLATE 데이터 구조

[영어 100문항](../data/english100/benchmark_cases.jsonl)은 좌표 기반 `mock-kitchen-4`에서 실행한다. 파일은 한 줄에 한 문항을 담는 JSONL이다. 같은 `id`에 Q, S, L, A, T, E가 연결된다. [파일 목록과 생성 방법](../data/README.md)

| 구성 | 필드 | 내용 |
| --- | --- | --- |
| Q | `question` | 주문 언어, 최초 주문, 재확인 문장, 구조 난이도와 이해 난이도 |
| S | `state` | 재고를 포함한 초기 주방 스냅샷 |
| L | `linguistics` | 최초 주문서 `initial`과 재확인 주문서 `clarified` |
| A | `answer` | 완성 주문이 만족해야 하는 제작 요구조건 |
| T | `tool_calling` | 대상과 인자를 지정한 참조 도구 호출 배열 |
| E | `execution` | 참조 T를 재생한 `trace`와 `final_state` |

`environment_version`으로 상태와 도구의 계약을 확인한다. `source`는 위키의 문항 위치(`wiki_key`), 판과 분류, 레시피 근거를 보존한다. `review`는 L·A·E의 검수 상태를, `reference_evaluation`은 참조 실행의 판정을 기록한다. [이전 환경 0.2의 기록 형식](../legacy/docs/schema_rules.md)

## Q와 L

`order_text`는 최초 주문이고 `clarification_text`는 고객에게 다시 물었을 때 얻는 문장이다. `difficulty.ocs`는 A를 바탕으로 계산한 구조 난이도다. `difficulty.lcs.initial`과 `difficulty.lcs.clarified`는 검수자가 고른 이해 난이도이며 수집 전에는 null이다.

두 L은 공통 객관식 주문서 `l-form-v3`를 사용한다. 공식 L과 검수 상태는 같은 문항에 보관하고, 출처인 작성본과 컨센서스는 별도 결과 파일에 보관한다. [L 주문서 형식과 L/A 경계](linguistics_form.md) · [익명 작성본과 합의 근거](annotation_consensus.md)

## S와 E

S에는 `inventory`, `pizza_count`, `pizzas`, `submitted`와 시간·오븐·설정 등 복원에 필요한 값이 들어간다. 피자 스냅샷은 `pieces`에 토핑 좌표를, `coatings`에 소스와 치즈의 격자 칸을 보존하고 `cut_angles`와 `history`도 기록한다. CLI의 공개 관측에서는 도포 격자를 영역별 `coverage`로 제공하고 내부 복원용 필드를 제외한다. [환경과 도구](mock_game.md)

E의 `trace`에는 실제 호출의 이름, 인자, 성공 여부와 오류가 들어간다. `final_state`는 실행이 끝난 주방 스냅샷이다. 결과 판정은 A와 제출 상태를 사용한다. [실행 채점](execution_scoring.md)

## A의 제작 요구조건

A는 주문·재확인·원본 레시피와 공통 제작 규칙을 대조해 작성한다. `pizza_count`는 판수다. `pizzas`의 조건들은 완성된 피자와 순서에 관계없이 일대일로 대응한다. 여러 해법을 명시할 때는 `alternatives`에 완성 주문 조건을 각각 기록하며 하나의 대안을 통째로 만족해야 한다.

| 피자 조건 | 기록 방법 |
| --- | --- |
| `dough` | `regular`, `wheat` 등 도우 종류 |
| `sauce` | 소스 종류 목록. `["any"]`는 종류가 자유로운 소스 있음, `[]`는 소스 없음 |
| `sauce_placement` | 소스별 영역. 예를 들어 `{"tomato":"left","pesto":"right"}` |
| `cheese`, `cheese_placement` | 치즈 유무와 치즈 영역 |
| `toppings` | 정확히 일치해야 하는 토핑 종류. `[]`는 토핑 없음 |
| `topping_counts` | 토핑별 수량 조건. 정수, `{"min":1,"max":9}` 범위, `{"left":9,"right":3}` 반쪽별 수량을 지원 |
| `topping_count` | 전체 토핑 수량 조건 |
| `topping_placement` | 토핑별 영역 |
| `allow_half_swap` | 반반 피자의 좌우를 일관되게 바꿔도 되면 true |
| `bake`, `cuts` | 굽기 한 번은 `normal`, 두 번은 `well_done`. 조각 수 0은 커팅 없음 |

영역은 `whole`, `left`, `right`로 기록한다. 생략한 속성은 실행 가능한 값 중 자유롭게 선택할 수 있다. `toppings`에 적고 수량을 생략한 토핑은 하나 이상 필요하다. 위치 조건을 적은 재료만 해당 위치를 검사한다. T와 상태는 실제 재료의 이름을 사용한다. [피자 제작 조건](pizza_domain_rules.md) · [Reasoning 검증](model_runs.md#응답-규약과-채점)

## T의 행동 계획

각 항목에는 `tool`과 `args`가 있다. 예를 들어 `{"tool":"place_toppings","args":{"pizza":1,"kind":"olive","points":[[-0.4,0.2],[0.4,0.2]]}}`는 피자 1의 두 지점에 올리브를 놓는다. 커팅은 각도로 지정한다. Planning은 실행과 최종 결과를, Tool Use는 제공한 계획의 이행과 최종 결과를 채점한다. [예시 계획](../examples/mock_game_olive.json) · [CLI 도구](tool_use_cli.md)

## 모델에 제공하는 입력

`pizzabench.task_inputs.build_task_input`과 각 평가 실행기가 아래 입력을 구성한다.

| Task | 모델 입력 |
| --- | --- |
| NLU | 최초 주문. 재확인 조건에는 재확인 문장도 제공 |
| Reasoning | 재확인까지 반영한 참조 L과 공통 메뉴 |
| Planning | 초기 S, 참조 A, 제작 도구 명세 |
| Tool Use | 초기 S, 참조 T, 제작 도구 명세 |
| Computer Use | 참조 T를 설명한 제작 지시, 최초 주문과 재확인 발화가 함께 표시된 주방 화면, 화면 조작 도구 |
| E2E | 최초 주문, 초기 S, 공통 메뉴, 제작 도구 명세. 재확인은 도구 호출로 공개 |
| 단계 연결형 E2E | NLU 입력에서 시작해 생성한 L과 A를 다음 단계로 전달 |

원본 레시피 근거와 참조 실행은 검수와 채점에 사용한다. Task에서 허용한 입력만 모델에 전달한다. [평가 규칙](benchmark_rules.md)
