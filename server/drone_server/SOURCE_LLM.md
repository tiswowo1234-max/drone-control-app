# LLM 판별 코드 출처 (`detector.py`)

조원 위치 인식 저장소의 AI(LLM) 사건 판별 코드를 서버로 옮겼다(2026-11-30, 사용자 결정: 조원 OpenAI 코드 사용).
원본은 고치지 않았다.

- 원본: `C:\dev\drone-localization-main\incident_detection\LLM_detects\` (조원 저장소 사본, 2026-11-21 병합 때 동의 받음)
- 옮긴 날: 2026-11-30

| 여기 (`detector.py`) | 원본 | 고친 곳 |
|---|---|---|
| `PRICES`, `CATEGORY_EXAMPLES`, `URGENCY_DEFINITIONS` | `config.py` | 값 그대로. 언어·모델·예산은 `config/settings.toml` `[incident] llm_*`로 옮김 (`language` 기본 English → **Korean**, `image_detail` auto → **high**, 예산 상한은 서버 쪽 별도 `llm_stop_at_usd` 3.0) |
| `Urgency`, `ImageQuality`, `Detection` | `schema.py` | 그대로 (`Location`·`Report`·`Usage`는 쓰지 않음 — 서버 사건 형식(api.md 3.5)이 그 역할) |
| `system_prompt()`, `user_prompt()` | `prompts/system.j2`, `prompts/user.j2` | jinja2 의존을 없애려고 같은 문장을 파이썬으로 만든다. 원본 user.j2에서 TODO였던 위치(`Location`)를 사건의 지도 좌표·위경도로 채움. **추가(2026-11-30 사용자 결정):** 시스템 프롬프트에 "사진이 거꾸로 보일 수 있으니 내용으로 위쪽을 먼저 판단" 한 단락. **추가(2026-12-05 사용자 결정, `[incident] llm_risk_bias`):** 위험 편향 3문장 `RISK_BIAS` — 조금이라도 위험 가능성이 있으면 위험, 애매하면 사람이 다시 확인(needs_human_review), 그때도 추정 상황을 설명에 |
| `OpenAIDetector` | `detector.py` `Detector` | 같은 Responses API 호출·Structured Outputs·비용 계산. 바꾼 것: `.env`를 `server/.env` → 저장소 맨 위 `.env` 순서로 직접 읽음(python-dotenv 없음), 이미지 파일 대신 JPEG 바이트, 비용 기록 `server/logs/llm_spend.csv`(열 `run_id`·`image_id` 대신 `incident_id`), 실패는 한국어 `DetectError`로, 서버를 막지 않게 스레드에서 실행 |
| `FakeDetector` | (새로 작성) | API 없이 시험·시연용 |

복사하지 않은 것: `.env`(API 키), `evaluate.py`, `dataset.py`, `image_io.py`, 시험 사진(`data/photos/`).

**API 키**는 저장소 맨 위 `.env`(또는 `server/.env`)에 `OPENAI_API_KEY=sk-...` 한 줄로 넣는다. `.gitignore`가 `.env`를 막지만, 커밋 전에 `git status`로 다시 확인한다.
