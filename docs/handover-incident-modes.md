# 인수인계: 사건 경보 모드 3가지 실물 시험 (2026-11-30)

> **대상:** 실물 시험을 맡은 조원과 그 조원의 Claude. 먼저 `CLAUDE.md` → 이 문서 → `docs/api.md` 14·15장 순서로 읽는다.
> 결정 근거는 `docs/decisions.md` 2026-11-30 줄들에 있다.

## 1. 무엇이 바뀌었나
- **`main`에 병합됨** (PR #4, 2026-11-30): 사진 확인·경보 모드 작업(브랜치 `feat/photo-inspect`) + 조원 `fix/mac-real-drone` 11-30 실물 수정.
- **앱 설정 → '사건 경보 모드'** 에서 셋 중 하나를 고른다(착지·호버링 중에만, 서버를 다시 켜면 `[incident] method` 값 = mode 1).

| 모드 | 값 | 동작 | LLM |
|---|---|---|---|
| mode 1 | `border` | 출동 중 **검은 테두리 사진**(안쪽 13×19cm + 테두리 2cm = 바깥 17×23cm)을 보면 출동을 멈추고 → rc로 사진 중심 위 → `cw/ccw`로 긴 변에 맞춤 → **30cm**까지 하강 → 촬영 → LLM 판별 → 50cm로 올라가 호버링 | ✅ OpenAI |
| mode 2 | `slot` | S1~S4 슬롯 위에서 호버링하면 슬롯 영역을 잘라 경보 (예전 방식) | ❌ |
| mode 3 | `tag` | 지도 태그 중 **0·4·16·19번**(`[incident] alert_tag_ids`)을 보면 출동·귀환·따라가기를 멈추고 호버링 + 경보. 같은 태그는 한 번만 | ❌ |

- mode 1 감지는 **출동(goto) 명령 뒤에만, 출동당 한 장**. 방금 확인한 사진 30cm 안은 3분 동안 다시 확인하지 않는다(목표가 그 사진이면 다시 함).
- 사진 위아래는 테두리로 알 수 없어 **LLM이 내용으로 판단**한다(놓는 방향 약속 없음).

## 2. 시험 전에 준비할 것
1. **코드:** `git switch main` 후 `git pull` (따로 브랜치를 바꿀 필요 없음).
2. **API 키:** 저장소 맨 위(또는 `server/`)에 `.env` 파일을 만들고 `OPENAI_API_KEY=sk-...` 한 줄. **git에 올리지 않는다**(`.gitignore` 처리됨). 키는 저장소 주인에게 따로 받는다.
   키가 없으면 판별만 실패(앱 '판별 실패: API 키 없음')하고 비행·사진 보고는 된다. 비용은 `server/logs/llm_spend.csv`, 합계 $3에서 멈춤(`[incident] llm_stop_at_usd`). 한 장 약 $0.0004, 약 10초.
3. **패키지:** 서버 실행 파일이 `openai`가 없으면 자동 설치한다(`run_server.bat`/`.sh`). 직접: `server/.venv` 에서 `pip install -r requirements.txt`.
4. **인쇄:** 검은 테두리 사진 — 바깥 **17×23cm**, 검은 테두리 **2cm**, 안쪽 13×19cm에 상황 사진(흑백 카메라라 대비가 큰 사진이 좋다). 100% 크기로 인쇄해 자로 확인.
5. **드론 없이 먼저:** `start_demo_no_drone.bat`(Mac `.command`) — 합성 카메라가 예전 S4·S2 자리에 시험 사진을 그린다. 앱에서 세 모드를 바꿔 가며 출동해 흐름을 본다. LLM 비용 없이 하려면 `[incident] detect_backend = "fake"`(시험 뒤 되돌릴 것).

## 3. 실물 시험 순서 (권장)
**0. 공통:** `[real] rc_per_cm_s`(지금 1.0 [임시])를 먼저 맞춘다 — mode 1 정렬과 차 따라가기가 같이 쓴다. TT `rc` 값 1이 몇 cm/s인지 재서 `rc 값 = cm/s × rc_per_cm_s`가 되게.

**1. mode 1 — 손으로 들고 (비행 없이)**
- 사진을 바닥 지도 위에 놓고 드론을 손으로 50cm에 든다. 연결 프로그램 창의 `[사진]` 줄 확인(vision/README 5-2):
  - 사진을 드론 **앞쪽**에 두면 `앞 +`, **오른쪽**이면 `오른쪽 +`, 높이 ≈ 거리센서 값, 드론을 시계 방향으로 돌리면 `긴 변` 각도가 줄어드는지(시계 + 기준).
  - 지도 건물·태그를 사진으로 잘못 잡지 않는지(오검출). 잘못 잡으면 `[inspect] size_tol`·`max_border_gray`·`min_contrast`를 조인다.
- 부호가 틀리면 고치지 말고 먼저 기록하고 Claude에게 로그를 보여 준다(`vision/logs/bridge-날짜.log`).

**2. mode 1 — 비행**
- 사진 근처로 출동 → `PHOTO_FOUND` → 정렬 → 30cm → 촬영 → 앱에 사진(판별 중) → 판별 결과 → `INSPECT_DONE`(50cm 호버링).
- 확인할 것: 30cm 호버링 안정성(밀리면 `[inspect] min_alt_cm`을 올림), 정렬이 흔들리면 `gain_per_s`·`vz_gain_per_s`를 줄임, 회전 방향이 맞는지(반대로 돌면 회전 부호 문제 — Claude에게), 촬영까지 시간(합성에서 3~6초), 판별 결과가 실제 사진 내용과 맞는지.
- 포기 알림: `PHOTO_LOST`(사진 놓침), `INSPECT_TIMEOUT`(40초), `PHOTO_CAPTURE_FAILED`(촬영 사진이 안 옴). 모두 50cm로 올라가 호버링.

**3. mode 2 — S1~S4**: 앱 지도의 보라색 슬롯을 눌러 출동 → 슬롯 위 호버링 → 경보·사진(예전과 같음).

**4. mode 3 — 경보 태그**
- 드론을 손으로 들고 0·4·16·19번 위에 → 연결 프로그램 창 `[경보 태그]` 줄, 앱 경보(vision/README 5-3).
- 비행: 태그 쪽으로 출동 → 보이면 멈춤 + `TAG_ALERT`. 4cm 태그는 50cm에서 약 16px라 **화면 가장자리에서 놓칠 수 있다**(합성에서 16번을 가끔 놓침).
- 다른 태그로 바꾸려면 `[incident] alert_tag_ids` (이륙 정렬 태그 37은 쓰지 말 것).

## 4. 안전 (그대로 유지됨)
- 정지·착륙·비상정지·새 출동·귀환은 사진 확인·태그 멈춤 중에도 바로 먹힌다. 앱 연결이 3초 끊기면 자동 착륙.
- 정렬 중 지도 경계·비행 반경 밖으로는 움직이지 않는다.
- 사진 확인 회전도 조원 11-30 수정(대답이 빠지면 방향 센서로 확인 후 필요할 때만 다시)을 쓴다.

## 5. 조정 값 한눈에 (`config/settings.toml`)
| 문제 | 값 |
|---|---|
| 사진을 못 찾음 / 엉뚱한 것을 찾음 | `[inspect] size_tol`, `max_border_gray`, `min_contrast`, `trigger_min_obs` |
| 정렬이 느림 / 흔들림 | `[inspect] gain_per_s`, `max_speed_cm_s`, `vz_gain_per_s`, `max_vz_cm_s`, `[real] rc_per_cm_s` |
| 너무 엄격해 촬영을 안 함 | `[inspect] center_tol_cm`, `yaw_tol_deg`, `alt_tol_cm`, `settle_s`, `align_timeout_s` |
| 촬영 높이 | `[inspect] fill_frac`, `min_alt_cm`(30) |
| 회전 뒤 또 돎 | `[inspect] rotate_settle_s` |
| 정렬 중 드론이 안 움직임 / 너무 흔들림 (12-02) | `[real] rc_min`(작은 rc를 이 크기로 키움, 10), `[inspect] hold_radius_cm`(이 안이면 수평 정지), `descend_radius_cm`(하강 시작 범위) |
| 같은 사진에 또 멈춤 | `[inspect] revisit_cm`, `revisit_s` |
| LLM | `[incident] detect`, `detect_backend`, `llm_model`, `llm_image_detail`, `llm_stop_at_usd`, `llm_risk_bias`(12-05, 위험 편향 — 시연용, false면 조원 원래 기준) |
| mode 3 태그 | `[incident] alert_tag_ids`, `report_cooldown_s` |

## 6. 시험 결과 기록
- 결정·실측은 `docs/decisions.md` 맨 위에 한 줄, 상태는 `CLAUDE.md` 인수인계·`docs/progress.md`.
- 서버 로그 `server/logs/server-날짜.log`(`사진 발견`, `정렬 완료`, `회전`, `경보 태그`), 연결 프로그램 로그 `vision/logs/bridge-날짜.log`(`[사진]`, `[경보 태그]`). 둘 다 git에 올리지 않는다.
- 코드를 고치면 테스트를 추가하고 세 묶음을 통과시킨다(지금 서버 254 · vision 101 · 앱 110, 명령은 dev-guide 7장). 커밋은 바꾼 파일만 `git add <경로>`.

## 6-0. (2026-12-05) 하강 없이 비행 고도에서 촬영 — api.md 16.5
- 12-05 실물에서 정밀 정렬이 ±10cm로 진동만 해서 **하강해서 찍기는 포기**(사용자 결정). 지금은 mode 1·4 모두: 멈춤 → 사진 쪽으로 가볍게 다가가기(6cm 안 한 번) → 테두리를 2초 안에 3번 같은 자리에서 보면 그 장을 바로 LLM으로.
- 서버 로그 `사진 확인: 사진 중심 … cm 안 — 다가가기 끝`, vision 창 `[사진] 촬영 cap-N 보냄 (… 3/3번 확인)` 또는 `마감까지 테두리를 못 씀 → 태그 기준으로 자른 사진`.
- 조정: 확실히 인식이 너무 안 되면 `[inspect] capture_stable_count`를 2로, 사진이 화면 가장자리에 걸리면 `nudge_tol_cm`을 줄인다. 예전 하강 방식으로 되돌리려면 `align_before_capture = true`.

## 6-1. mode 4: 태그 옆 고정 사진 (2026-12-02 추가, api.md 16장)
- 12-02 실물에서 mode 1 인식률이 낮아 추가. 같은 사진을 **6번 태그 인쇄물 윗변(태그 무늬 위쪽)에 맞닿게, 세로로** 붙인다 → 사진 중심 (153.1, 187.1) cm. 그림: `docs/images/tag6_photo_position.png`.
- 앱 설정 mode 4 → 지도 아래 갈색 '사진 확인' 버튼 → 드론이 사진 위로 가서 정렬(테두리가 맞으면 테두리, 아니면 6번 태그 기준) → 30cm 촬영 → LLM → 50cm 호버링.
- 테두리를 끝내 못 찾아도 태그로 계산한 자리를 잘라 보낸다(앱에 '태그 기준 (테두리 못 찾음)').
- 밝기 보정: vision 창 `[사진 후보] 테두리 밝기 137 > 134 — 밝기 테두리 137 / 바깥 223` 같은 줄이 나오면, 테두리/바깥 비율(여기선 0.61)보다 조금 크게 `[inspect] border_ratio_max`를 올린다(예: 0.65). 너무 올리면 지도 무늬를 사진으로 잘못 잡는다.
- 실물에서 볼 것: 30cm에서 6번 태그로 위치가 계속 재지는지(vision 상태 줄 `tracking`·태그 [6]), 회전 방향, 잘라낸 사진이 사진 안쪽과 맞는지.

## 7. 아직 모르는 것 (실물에서 확인)
- 실제 TT 카메라(흑백 320×240, 렌즈 왜곡·반사·자동 노출)에서 테두리 감지·오검출, 부호.
- 30cm 호버링 안정성, rc 속도 환산(`rc_per_cm_s`).
- LLM 판별 품질: 합성 그림은 '이상 없음·화질 낮음'으로 답했음(사진 안쪽 약 130×90px). 실제 인쇄 사진으로 확인.
- mode 3 태그 인식 거리·가장자리 놓침.
- 폰 화면(설정 화면, 판별 알림, 지도 표시)은 실기기로 본 적 없음 — APK 새로 빌드 필요(`CLAUDE.md` 환경 → APK 빌드).
