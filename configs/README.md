# API 키와 모델 설정

## 키 파일

`api_keys.example.json`을 같은 폴더에 `api_keys.local.json`으로 복사하고, 사용할 서비스의 빈 따옴표에 발급받은 키를 넣는다. 쓰지 않는 서비스는 빈 문자열로 둔다. `api_keys.local.json`은 Git에서 제외된다.

| JSON 항목 | 발급처 | 환경변수 |
| --- | --- | --- |
| `pizza_gpt_api` | OpenAI API 플랫폼 | `OPENAI_API_KEY` |
| `pizza_gemini_api` | Google AI Studio | `GEMINI_API_KEY` |
| `pizza_claude_api` | Claude Console | `ANTHROPIC_API_KEY` |
| `pizza_vllm_api` | 인증을 사용하는 로컬 vLLM 서버 | `VLLM_API_KEY` |

설정된 환경변수는 파일보다 먼저 쓴다. 기존 키 파일의 서비스 이름, 모델 계열 이름과 환경변수 이름도 읽는다. 인증 없이 실행하는 vLLM 서버에는 `pizza_vllm_api`를 빈 문자열로 둔다. 다른 위치의 키 파일은 GUI와 CLI의 `--api-keys`로 지정한다. 키를 공유 파일, 스크린샷, 채팅에 넣지 않는다.

## 모델과 가격

`agent_models.json`에는 서비스별 기본 모델과 평가용 가격표, vLLM에 보낼 모델별 요청 설정이 있다. `checked_on`은 공식 가격표를 확인한 날짜다. 2026-11-27에 OpenAI 기본 모델을 `gpt-6-luna`로 바꾸고 GPT-6.2 Sol과 Astra 등의 공개 가격을 추가했다. 기존 모델 ID는 명시해서 실행할 수 있다. [OpenAI 가격표](https://developers.openai.com/api/docs/pricing) · [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) · [OpenAI 지원 종료 일정](https://developers.openai.com/api/docs/deprecations)

단가는 Standard 유료 요청에서 캐시를 사용하지 않은 기본 길이의 텍스트 100만 토큰당 USD다. `next_rate`는 `effective_on`부터 적용하는 단가다. `valid_through`가 지나거나 등록된 단가가 없으면 비용은 미확인으로 표시하고 사용량을 기록한다. 날짜는 UTC로 해석한다. 장문 구간, 캐시 할인, 배치와 이미지 과금은 별도로 적용될 수 있다. [Gemini 가격표](https://aistudio.google.com/docs/pricing) · [Claude 가격표](https://platform.claude.com/docs/en/about-claude/pricing)

계정에 허용된 모델은 GUI의 `목록` 버튼이나 `python -m pizzabench.game_cli --list-models --ai-provider <서비스>`로 확인한다. 실행 옵션과 로컬 모델의 서빙 자료는 [모델 실행](../docs/model_runs.md)에 있다.

## 결과 저장 위치

이 컴퓨터의 결과 폴더를 지정하려면 Git에서 제외되는 `results_dir.local.txt`에 경로를 한 줄로 적는다. [결과 디렉터리](../docs/model_runs.md#실행-결과-디렉터리)
