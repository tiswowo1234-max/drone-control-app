# 앱 ⇄ 중계 서버 API 명세 (초안 v0.12)

> 상태: **초안**. 2단계(2026-11-21~)부터 조원 위치 인식 코드는 우리 프로젝트 `vision/`에 병합되어 이 명세를 따른다.
> 전체 흐름: XIAO 카메라 →(Wi-Fi 영상)→ `vision/` 연결 프로그램 →(7·8·9장)→ 중계 서버(노트북) →(3·10장)→ 앱
> 바뀌면 이 문서의 버전과 변경 기록을 먼저 고친 다음 코드를 고친다.

## 1. 연결
- 방식: WebSocket, 메시지는 UTF-8 JSON 한 개씩
- 주소: `ws://<서버 IP>:8000/ws` (예: PC가 `192.168.0.10`이면 `ws://192.168.0.10:8000/ws`)
- 앱 하나만 연결하는 것을 기본으로 한다. 여러 개가 연결되면 모두 상태를 받지만, 명령은 마지막에 연결한 앱만 보낼 수 있다.
  제어 권한이 없는 앱이 명령을 보내면 `BUSY`로 거부한다. 제어 권한이 바뀌면 `CONTROLLER_CHANGED` 이벤트를 보낸다.
- **명령권 넘겨받기:** 명령권을 가진 앱의 연결이 끊기면, 남아 있는 앱 중 **가장 최근에 연결된 앱**이 즉시 명령권을 넘겨받는다
  (`CONTROLLER_CHANGED` 이벤트). 비행은 계속되고, 이후 생존 신호는 새 명령권 앱의 `ping`으로 판단한다.
  남은 앱이 하나도 없으면 4.2의 자동 착륙 규칙을 따른다.

## 2. 좌표계 (모든 위치 값의 기준)
- 단위: **cm**
- 원점 (0, 0): 바닥 지도의 **왼쪽 아래 모서리** (지도를 정방향으로 놓았을 때)
- x: 지도 오른쪽이 +, y: 지도 위쪽이 +, z: 바닥에서의 높이
  - **주의:** "지도 오른쪽/위쪽"이 실제 동쪽/북쪽과 같다고 가정하지 않는다. (확정 지도는 약 1° 회전, 이전 지도는 약 30° 회전이었다.)
- yaw: 도(°). 지도 위쪽(+y)이 0, 시계 방향이 +
- 미션패드 좌표를 이 좌표계로 바꾸는 일은 **서버(조원 코드)의 책임**이다. 앱은 이 좌표계만 안다.
- 위도·경도는 앱에서 화면 표시용으로만 계산한다 (`config`의 `geo` 참고).

## 3. 서버 → 앱

### 3.1 `config` — 연결 직후 1회 전송
```json
{
  "type": "config",
  "api_version": "0.7",
  "map": { "width_cm": 250, "height_cm": 250 },
  "home": { "x_cm": 153.2, "y_cm": 70.2 },
  "limits": {
    "max_radius_cm": 150,
    "min_alt_cm": 50,
    "max_alt_cm": 150,
    "default_alt_cm": 80,
    "min_battery_pct": 20,
    "link_timeout_s": 3
  },
  "no_fly_zones": [
    { "name": "예시 구역", "polygon_cm": [[100, 100], [130, 100], [130, 130], [100, 130]] }
  ],
  "geo": {
    "sw": { "lat": 36.3639270, "lon": 127.3589258 },
    "se": { "lat": 36.3640364, "lon": 127.3669092 },
    "nw": { "lat": 36.3703837, "lon": 127.3587905 },
    "ne": { "lat": 36.3704931, "lon": 127.3667739 },
    "rotation_deg": 0.97
  },
  "backend": "sim",
  "vision_modes": ["esp32", "tt_down"],
  "photo_slots": [
    { "slot": 1, "name": "S1 교육지원동 (W8)", "center_cm": { "x_cm": 30.9, "y_cm": 228.6 },
      "corners_cm": [[21.9, 228.8], [34.5, 236.9], [39.9, 228.5], [27.3, 220.4]] }
  ]
}
```
- 숫자는 모두 예시이며 서버 설정 파일에서 정한다.
- `api_version`: 서버가 따르는 이 명세의 버전.
- `backend`: `mock`(Unity 없는 가짜 드론) · `sim`(시뮬레이터) · `real`(실제 드론). 화면 표시용이다.
- `vision_modes` (v0.7): 앱에서 고를 수 있는 위치 추적 카메라 모드 (11장). 앱은 이 목록으로 전환 버튼을 만든다.
- `photo_slots` (v0.7): 사건 사진 슬롯 S1~S4 (`config/settings.toml`의 `[[photo_slots]]`). 앱은 지도에 표시하고, 누르면 그 `center_cm`을 출동 목표로 놓는다(9장 슬롯 촬영).
  ~~(v0.9) slot이 아니면 빈 목록~~ → **(v0.10) 항상 전체 목록을 보낸다.** 앱은 사건 경보 모드가 `slot`일 때만 그린다(15장).
- `geo`: 지도 이미지 **네 모서리**의 위도·경도 (`config/settings.toml`의 `[geo]`).
  - `sw`/`se`/`nw`/`ne`는 **이미지 기준** 왼쪽아래/오른쪽아래/왼쪽위/오른쪽위이며 실제 방위가 아니다.
  - 지도가 회전되어 있을 수 있으므로 두 모서리만으로 보간하지 않는다(이전 지도에서는 최대 약 380m 틀렸다). **반드시 네 모서리 쌍선형 보간**을 쓴다.
    `u = x_cm / width_cm`, `v = y_cm / height_cm`일 때
    `lat = (1-u)(1-v)·sw + u(1-v)·se + (1-u)v·nw + uv·ne` (lon도 같은 식)
  - `rotation_deg`: 이미지 +x축이 동쪽에서 반시계로 돈 각도 (참고용)

### 3.2 `state` — 주기적으로 전송 (약 5Hz)
```json
{
  "type": "state",
  "ts": 1763000000.123,
  "connected": true,
  "flying": true,
  "mode": "moving",
  "pos": { "x_cm": 120.5, "y_cm": 88.0, "z_cm": 80.0, "yaw_deg": 0 },
  "pos_source": "estimate",
  "target": { "x_cm": 150, "y_cm": 100 },
  "battery_pct": 76,
  "vision": { "mode": "tt_down", "bridge_connected": true, "bridge_mode": "tt_down", "camera_ok": true, "video_live": true }
}
```
- `connected`: 서버가 드론(또는 시뮬레이터)과 통신 중인지 여부
- `mode`: `idle`(착지) · `taking_off` · `hovering` · `moving` · `returning` · `landing` · `emergency` · `following`(v0.8, 차 따라가는 중, 13.5) · `inspecting`(v0.9, 검은 테두리 사진 위에서 정렬·촬영 중, 14장)
- `pos_source`: `vision`(카메라 사진 기반 위치 추정, 7장) · `estimate`(명령 누적 추정) · `mission_pad`(미션패드 측정) · `sim_truth`(시뮬레이터 디버그 값)
- `pos`, `battery_pct`는 모를 때 `null`이다.
- `target`은 이동 중이 아니면 `null`이다.
- `vision` (v0.7): 위치 추적 카메라 상태 (11장). `mode` = 서버가 정한 모드, `bridge_connected` = 연결 프로그램 연결 여부,
  `bridge_mode`/`camera_ok` = 연결 프로그램이 마지막으로 알린 실제 모드·카메라 상태(모르면 `null`), `video_live` = 영상이 들어오는 중인지.
  `bridge_mode`가 `mode`와 다르면 앱은 "전환 중"으로 표시한다.

### 3.3 `ack` — 명령마다 1회 응답
```json
{ "type": "ack", "id": "c-17", "ok": false, "error": "OUT_OF_BOUNDS", "message": "지도 경계 밖 좌표입니다" }
```
- 명령을 **접수했는지**에 대한 응답이다. 비행이 끝났는지는 `state.mode`로 확인한다.
- 성공(`ok: true`)이면 `error`와 `message`는 없다.

### 3.4 `event` — 알림
```json
{ "type": "event", "level": "warn", "code": "LINK_LOST_LANDING", "message": "앱 연결이 끊겨 자동 착륙합니다" }
```
- `level`: `info` · `warn` · `error`
- 앱은 `code`를 몰라도 `message`를 그대로 보여 주면 된다. 현재 서버가 쓰는 코드:

| code | 의미 |
|---|---|
| `LINK_LOST_LANDING` | 앱 ping이 끊겨 자동 착륙 |
| `EMERGENCY_STOP` | 비상 모터 정지 실행됨 |
| `LOW_BATTERY` | 배터리 부족 경고 |
| `DRONE_CONNECTED` / `DRONE_DISCONNECTED` | 드론(시뮬레이터) 연결 변화 |
| `CMD_FAILED` | 접수된 명령이 실행 중 실패 |
| `CONTROLLER_CHANGED` | 명령 권한을 가진 앱이 바뀜 |
| `ALREADY_LANDED` | 이미 착지 상태라 착륙 명령을 무시 |
| `BAD_REQUEST` | 앱이 보낸 메시지가 JSON 형식이 아님 |
| `DRONE_LANDED_ITSELF` | (v0.7) 실제 TT가 스스로 착륙함(배터리 부족·명령 끊김·충돌 등). 서버가 TT 높이로 감지해 `mode`를 `idle`로 바꾼다 |
| `TARGET_TOO_CLOSE` | (v0.7) 출동 목표가 현재 위치에서 20cm 이내라 움직이지 않음(TT 최소 이동 거리) |
| `ALIGN_START` | (2026-11-25) 초기 정렬 시작: 태그 ID n 위로 이동 |
| `ALIGN_DONE` | (2026-11-25) 초기 정렬 완료: 위치·방향 보정값 |
| `ALIGN_FAILED` | (2026-11-25, warn) 태그 위에서 제한 시간 안에 카메라 위치(또는 방향 보정)가 모이지 않음 — 추정 위치로 계속 비행 |
| `ALIGN_SKIPPED` | (2026-11-25, warn) 현재 위치를 모르거나 가장 가까운 태그가 너무 멀어 정렬을 건너뜀 |
| `FOLLOW_START` | (v0.8) 차 따라가기 시작 (13.5) |
| `UGV_LOST` | (v0.8, warn) 따라가는 중 차를 `[follow] coast_s` 동안 못 봐서 멈추고 호버링 |
| `FOLLOW_EDGE` | (v0.8, warn) 따라가다 지도 경계·비행 반경·금지 구역에 닿아 그 방향 속도를 0으로 함 (따라가기는 계속) |
| `PHOTO_FOUND` · `PHOTO_LOST` · `PHOTO_CAPTURE_FAILED` · `INSPECT_TIMEOUT` · `INSPECT_DONE` · `DETECT_DONE` · `DETECT_FAILED` | (v0.9) 검은 테두리 사진 확인·LLM 판별 (14.4) |
| `TAG_ALERT` | (v0.10, warn) mode 3 경보 태그 인식 — 멈추고 호버링 (15.3) |
| `DEMO_START` · `DEMO_CAR_STARTED` · `DEMO_FOLLOW` · `DEMO_DONE` · `DEMO_FAILED` | (v0.12) 차 따라가기 시연 시퀀스 (17장) |
| `PHOTO_CHECK_START` · `PHOTO_CHECK_TAG_ONLY` | (v0.11) mode 4 사진 확인 시작 / 테두리를 못 찾아 태그 기준으로 정렬·촬영 (16장) |
| `INCIDENT_NEW` | 새 사건 사진이 보고됨 (3.5의 `incident` 메시지와 함께 보낸다. 앱은 `incident`를 처리하면 이 event는 무시해도 된다) |

### 3.5 `incident` — 새 사건 보고 (v0.7)
`vision/`이 사건 사진을 찾아 서버에 보고(9장)하면, 서버가 **모든 앱**에 1회 보낸다.
```json
{
  "type": "incident",
  "incident": {
    "id": "inc-3",
    "ts": 1763000000.4,
    "slot": 4,
    "place": "slot S4, unnamed building",
    "pos": { "x_cm": 46.6, "y_cm": 89.0 },
    "geo": { "lat": 36.3662462, "lon": 127.3603673 },
    "drone_pos": { "x_cm": 44.1, "y_cm": 83.1, "z_cm": 79.0 },
    "photo_url": "/incidents/inc-3/photo.jpg",
    "mode": "tt_down",
    "method": "slot",
    "detection": null,
    "detection_status": "off",
    "detection_error": null,
    "capture_id": null
  }
}
```
| 필드 | 설명 |
|---|---|
| `id` | 서버가 붙이는 고유 문자열 (`inc-1`, `inc-2`, … 서버를 다시 켜면 1부터) |
| `ts` | 사진을 찍은 시각 (유닉스 초) |
| `slot` | 사진 슬롯 번호 1~4 (S1~S4). 슬롯 밖에서 찾았으면 `null` |
| `place` | 사람이 읽는 장소 설명 (조원 코드의 `location.name`에서 좌표 부분을 뺀 것). 없으면 `null` |
| `pos` | 사진 중심의 지도 좌표 (cm, 2장 좌표계). 모르면 `null` |
| `geo` | 사진 위치의 위도·경도 (표시용). 모르면 `null` |
| `drone_pos` | 사진을 찍을 때 드론 위치 (cm). 모르면 `null` |
| `mode`, `method` | 찍은 카메라 모드(`esp32`/`tt_down`)와 방식(`slot`/`photo_finder`). 모르면 `null` (9.1) |
| `photo_url` | 사진(JPEG) 주소. 서버 주소 뒤에 붙여 `http://<서버 IP>:8000/incidents/inc-3/photo.jpg`로 내려받는다 (10.1) |
| `detection` | AI 판별 결과. 아직 없으면 `null`. (v0.9) `[incident] detect = true`이면 서버가 LLM에 보내고, 결과가 오면 `incident_update`(14.5)로 채워 다시 보낸다 |
| `detection_status` | (v0.9) `off`(판별 안 함) · `pending`(LLM 판별 중) · `done`(`detection` 있음) · `failed`(실패) |
| `detection_error` | (v0.9) `failed`일 때 한국어 이유, 아니면 `null` |
| `capture_id` | (v0.9) 서버가 요청한 촬영(14.3)이면 그 id, 아니면 `null` |
| `tag_id` | (v0.10) mode 3(`method: "tag"`) 경보 태그 번호, 아니면 `null` (15장) |
| `crop_source` | (v0.11) mode 4 사진을 무엇으로 잘랐나: `border`(검은 테두리) / `tag`(태그로 계산한 위치 — 테두리 못 찾음), 그 밖은 `null` (16장) |

`detection`이 있을 때 (조원 코드 `LLM_detects/schema.py`의 `Detection`과 같음):
```json
{ "is_abnormal": true, "category": "fire", "urgency": "high", "needs_human_review": false,
  "image_quality": "good", "description": "건물 앞에서 연기가 난다", "observations": "...", "model": "..." }
```
- `urgency`: `none` · `low` · `medium` · `high`, `image_quality`: `good` · `degraded` · `unusable`
- (v0.9) 앱은 `detection_status`로 "판별 중" / 결과 / "판별 실패(이유)" / "판별 없음"을 표시한다.

### 3.6 `incidents` — 최근 사건 목록 (v0.7)
앱이 연결하면 `config` 바로 다음에 1회 보낸다. 서버가 기억하는 최근 사건(최신이 앞, 최대 `[incident] keep`개)이다.
```json
{ "type": "incidents", "items": [ { "id": "inc-3", "...": "3.5의 incident와 같은 형식" } ] }
```
- 서버는 사건을 **메모리에만** 둔다. 서버를 다시 켜면 목록이 비고 사진도 사라진다.
- "확인함" 표시는 앱이 스스로 기억한다(서버에 보내지 않는다).

## 4. 앱 → 서버

### 4.1 `cmd` — 명령
```json
{ "type": "cmd", "id": "c-17", "cmd": "goto", "x_cm": 150, "y_cm": 100, "z_cm": 80 }
```
| cmd | 추가 필드 | 설명 |
|---|---|---|
| `takeoff` | — | 이륙 후 `default_alt_cm`에서 호버링. (2026-11-25) `[align] enabled`이고 카메라 위치(vision)가 있으면, 연결 후 첫 이륙 때 **초기 정렬**(가장 가까운 AprilTag 위로 가서 위치·방향 확정)을 먼저 한다. 그동안 `mode`는 `taking_off` |
| `goto` | `x_cm`, `y_cm`, (`z_cm` 생략 시: `[limits] fixed_alt = true`이면 `default_alt_cm`(v0.7, 시연 전 고도 고정 — `return_home`의 이동 고도도 같음), false면 현재 고도를 `min_alt_cm`~`max_alt_cm`로 맞춘 값) | 목표 지점으로 이동. 착지 상태이면 이륙부터 한다 |
| `stop` | — | 그 자리에서 호버링 |
| `land` | — | 그 자리에 착륙 |
| `return_home` | — | `home`으로 이동한 뒤 착륙 |
| `set_vision_mode` | `mode`: `esp32` / `tt_down` | (v0.7) 위치 추적 카메라 전환 (11장). `idle`·`hovering`일 때만, 아니면 `BUSY`. 목록에 없는 값이면 `BAD_REQUEST` |
| `set_incident_mode` | `mode`: `border` / `slot` / `tag` / `tag_photo` | (v0.10, v0.11에 `tag_photo` 추가) 사건 경보 모드 전환 (15장). `idle`·`hovering`일 때만, 아니면 `BUSY` |
| `photo_check` | — | (v0.11) mode 4 '사진 확인': 태그 옆 고정 사진으로 가서 정렬·촬영·LLM (16장) |
| `demo_start` | — | (v0.12) 차 따라가기 시연 시퀀스: 이륙 → 대로 위 대기 → 차 출발 → 차를 보면 자동 따라가기 → 끝 (17장) |
| `follow_start` | — | (v0.8) 드론이 차 뒤를 따라 난다 (13.5). 비행 중(`hovering`)이고 드론 카메라가 차 태그를 `[follow] start_max_age_s` 안에 봤을 때만. 멈춤은 `stop` |
| `emergency` | `confirm: true` | **모터 즉시 정지(추락)**. 앱에서 한 번 더 확인한 경우에만 보낸다 |

- `id`: 앱이 정하는 고유 문자열. `ack`에 그대로 돌려준다.
- `stop`, `land`, `emergency`는 다른 명령이 진행 중이어도 즉시 처리한다.
  (시뮬레이터는 진행 중인 이동 구간을 끊지 못해 `stop`이 약 2초 늦을 수 있다. `emergency`는 즉시.)
- 이동 중에 새 `goto`가 오면 기존 이동을 취소하고 새 목표로 간다.
- 이륙 중(`taking_off`)에 `goto`나 `return_home`이 오면 `BUSY`로 거부한다.
- 귀환 중(`returning`)에 새 `goto`가 오면 귀환을 취소하고 새 목표로 간다.
- 도착 판정: 각 축 오차가 약 20cm 미만이면 도착으로 본다(TT의 최소 이동 거리 제한). 목표에서 최대 약 20cm 벗어나 멈출 수 있다.

### 4.2 `ping` — 생존 신호 (1초마다)
```json
{ "type": "ping", "ts": 1763000000.5 }
```
- 비행 중에 서버가 **명령권을 가진 앱**에게서 `link_timeout_s`초 동안 `ping`을 받지 못하면 **자동 착륙**한다.
  (명령권 앱이 끊겨도 다른 앱이 남아 있으면 1장에 따라 명령권이 넘어가고, 그 앱의 `ping`으로 판단한다.)
  `cmd` 메시지도 생존 신호로 인정한다.

## 5. 오류 코드
| 코드 | 의미 |
|---|---|
| `OUT_OF_BOUNDS` | 지도 경계 밖 좌표 |
| `NO_FLY_ZONE` | 금지 구역 안의 좌표 |
| `TOO_FAR` | `home`에서 `max_radius_cm`보다 먼 좌표 |
| `ALT_LIMIT` | 고도 제한 밖 |
| `LOW_BATTERY` | 배터리가 `min_battery_pct` 미만이라 출동 거부 |
| `NOT_CONNECTED` | 드론과 연결되지 않음 |
| `BUSY` | 처리할 수 없는 상태 (예: 착륙 중) |
| `NOT_CONFIRMED` | `emergency`에 `confirm: true`가 없음 |
| `BAD_REQUEST` | 형식 오류 |
| `NOT_FLYING` | (v0.8) `follow_start`: 드론이 착지 상태 |
| `UGV_NOT_SEEN` | (v0.8) `follow_start`: 드론 카메라에 차 태그가 최근에 보이지 않음 |
| `WRONG_MODE` | (v0.7, `/vision/pose`만) 보낸 `mode`가 서버의 현재 위치 추적 모드와 다름 (11장) |

## 6. 안전 검사 위치
- 앱: 마커를 놓을 때 경계·금지 구역·반경을 미리 검사해 사용자에게 바로 알려 준다 (편의 목적).
- 서버: 모든 명령을 **다시 검사**한다 (최종 방어선). 앱 검사를 믿지 않는다.

## 7. 위치 추정 입력 (조원 위치 추정 코드 → 중계 서버)
조원의 카메라 위치 추정 코드가 추정한 위치를 서버에 넘기는 통로다. 앱은 이 값을 직접 받지 않고, 서버가 `state.pos`로 바꿔 전달한다.

### 7.1 좌표 형식 (조원 결과 화면 기준으로 통일)
- 단위: **m** (앱⇄서버의 cm와 다르다. 서버가 ×100 하여 cm로 바꾼다)
- 원점 (0, 0): 지도 **왼쪽 아래** (아래가 0)
- x: 지도 오른쪽(≈동쪽)이 +, y: 지도 위쪽(≈북쪽)이 +. 범위 0 ~ 2.5 m (지도 2.5m×2.5m)
- 방향 `yaw_deg`(선택): 2장과 같다. 지도 위쪽(+y)이 0, 시계 방향이 +
  - **주의(v0.7, 시험으로 확인):** 조원 모듈마다 기준이 다르다. `vision/`이 바꿔서 보낸다.
    - `esp32`(조원 `localization_app`): "북쪽(+y) 기준 반시계" → `yaw_deg = (-조원값) mod 360`
    - `tt_down`(조원 `incident_detection`): 이미 "북쪽 기준 시계"(나침반) → **그대로**
    - 위치 계산이 주는 yaw는 **카메라 화면 위쪽이 가리키는 방향**이다. `vision/`이 장착 각도(`[bridge] tt_mount_yaw_deg`/`esp32_mount_yaw_deg`)를 더해 **드론 앞쪽 방향**으로 보낸다.
      TT 하단 카메라는 화면이 드론 앞쪽 기준 반시계 90° 돌아 있다(2026-11-21 실물 확인) → `tt_mount_yaw_deg = -90`.
    - 앱 영상(10.2)도 `[bridge] video_forward_up = true`면 드론 앞쪽이 화면 위로 오게 돌려 보낸다(TT는 세로 240×320이 됨).

### 7.2 보내는 방법: HTTP POST
- 주소: `http://<서버 IP>:8000/vision/pose` (같은 라즈베리파이에서 돌리면 `http://127.0.0.1:8000/vision/pose`)
- 본문 (JSON):
```json
{ "x_m": 0.20, "y_m": 2.33, "yaw_deg": 0.0, "confidence": 0.92, "ts": 1763000000.12 }
```
| 필드 | 필수 | 설명 |
|---|---|---|
| `x_m`, `y_m` | ✅ | 추정 위치 (m) |
| `yaw_deg` | | 드론 방향. 앱 화면 표시에만 쓰고, 비행 제어는 드론 자체 yaw 센서를 쓴다. 없으면 센서 값을 표시한다 |
| `z_m` | | (v0.7) 카메라로 추정한 높이 (m, 지도 바닥 기준). 있으면 앱의 `pos.z_cm` 표시에 쓴다. 없으면 TT 센서 높이. 비행 제어에는 쓰지 않는다 |
| `mode` | | (v0.7) 이 위치를 계산한 카메라 모드 `esp32`/`tt_down`. 서버 모드와 다르면 `WRONG_MODE`로 거부. 생략하면 검사하지 않는다(이전 도구 호환) |
| `confidence` | | 0~1 신뢰도. `[vision] min_confidence`보다 낮으면 `LOW_CONFIDENCE`로 거부, 0~1 밖이면 `BAD_REQUEST` |
| `ts` | | 사진을 찍은 시각 (유닉스 초). **순서 확인에만 쓴다**: 이전에 받은 값보다 오래된 `ts`는 버린다(응답은 `{"ok": true}`) |
- 응답: 성공 `{"ok": true}` / 실패(HTTP 400) `{"ok": false, "error": "OUT_OF_BOUNDS" | "LOW_CONFIDENCE" | "BAD_REQUEST" | "WRONG_MODE", "message": "한국어 설명"}`
- 서버가 vision 입력을 켜지 않은 상태(`--vision` 또는 `pos_source = "vision"` 아님)면 `BAD_REQUEST`로 거부한다.
- 보내는 빈도는 정하지 않는다(미정). 서버는 **가장 최근 값**만 쓴다.
  - 권장: `stale_s`(기본 1초) 안에 최소 2번, 즉 **1초에 2번 이상** 보내야 앱에 계속 `vision`으로 표시된다. 더 느리면 `stale_s`를 늘린다.

### 7.3 서버 동작
- 마지막 값을 **서버가 받은 시각** 기준으로 `[vision] stale_s`초(기본 1.0) 이내면 `state.pos_source = "vision"`, 그 위치를 쓴다.
- 그보다 오래되면 마지막 추정 위치에서부터 **명령 누적 추정**으로 이어 가고 `pos_source = "estimate"`가 된다.
- 지도 밖 좌표(여유 `[vision] margin_m` 포함)는 `OUT_OF_BOUNDS`로 거부한다.
- **위치 튐 거르기 (2026-11-30, `[vision] jump_*`):** 마지막으로 받아들인 위치 + 그 뒤 보낸 이동 명령에서 `jump_tol_cm` + 지난 시간 × `jump_drift_cm_s`
  (최대 `jump_max_cm`)보다 먼 값은 쓰지 않고 `{"ok": true, "ignored": "JUMP", "message": "..."}`로 답한다(오류 아님 — 보내는 쪽은 그대로 계속 보내면 된다).
  튄 값이 연속 `jump_confirm`번, 서로 `jump_confirm_cm` 안으로 오면 진짜 위치로 보고 받아들인다. 처음 값과 모드 전환 뒤 첫 값은 그냥 받는다.
- **방향 보정 (real, 2026-11-23, `[real] heading_from_vision`):** `confidence` ≥ `heading_min_confidence`인 값의 `yaw_deg`와 TT 방향 센서의 차이를
  모아(최근 `heading_samples`개, 흔들림 ≤ `heading_max_spread_deg`) 이동 방향 계산에 더한다. TT를 지도 위쪽이 아닌 방향으로 켜도 바르게 이동한다.
  TT를 다시 연결하면 새로 모은다. 보정값은 서버 로그의 `방향 보정:`과 `move_to ... (센서 …, 카메라 보정 …)`에 나온다.
- 상태 확인: 브라우저로 `http://<서버 IP>:8000/`을 열면 `vision.last_age_s`(마지막 값을 받은 뒤 지난 초)가 보인다.
- 시험용 가짜 송신 스크립트: `server/tools/fake_vision.py` (사용법은 `server/README.md`)
- 조원용 전체 설명서: `docs/teammate/interface.md`

## 8. 카메라 영상 입력 (`vision/` → 중계 서버) (v0.7)
카메라 영상은 `vision/` 연결 프로그램만 받는다(11장의 모드에 따라 ESP32 카메라 또는 TT 하단 카메라).
연결 프로그램은 위치 계산에 쓰는 프레임을 JPEG로 다시 압축해 서버에 넘기고, 서버가 앱에 나눠 준다(10장).

- 주소: `ws://<서버 IP>:8000/vision/video` (같은 노트북이면 `ws://127.0.0.1:8000/vision/video`)
- **연결 프로그램 → 서버**
  - **바이너리 메시지 하나 = JPEG 사진 한 장.** 흑백(TT 하단 카메라)이어도 그대로 JPEG로 보낸다.
    권장: 가로 `[video] send_width_px` 이하, 초당 `[video] send_fps`장 이하. 한 장 최대 `[video] max_frame_kb` KB(넘으면 서버가 버림).
  - 텍스트 메시지 `{"type": "bridge_status", "mode": "tt_down", "camera_ok": true, "message": "TT 하단 카메라 수신 중"}` —
    연결 직후, 모드를 바꾼 뒤, 카메라 상태가 바뀔 때 보낸다. `mode`는 연결 프로그램이 **실제로 쓰고 있는** 모드다.
- **서버 → 연결 프로그램 (자세·높이, 2026-11-23):** 텍스트 메시지 약 0.1초마다
  `{"type": "drone_state", "t": 1763000000.1, "pitch_deg": 1.0, "roll_deg": -2.0, "yaw_deg": 35.0, "tof_cm": 52.0, "h_cm": 50.0, "flying": true}`
  (아는 값만). 연결 프로그램은 TT 모드 위치 계산에 기울기(중력 방향)를 넣고, 카메라 높이가 `tof_cm`와 `[bridge] tt_tof_check_cm` 넘게 다르면 그 위치를 버린다.
  `[bridge] drone_state_max_age_s`보다 오래된 값은 쓰지 않는다. mock은 기울기 0·거리 센서 = 참값 높이.
- **서버 → 연결 프로그램:** 텍스트 메시지 `{"type": "vision_mode", "mode": "tt_down"}` — 연결 직후 1회, 그리고 앱이 모드를 바꿀 때(11장).
  연결 프로그램은 받으면 입력 카메라와 위치 계산 방식을 바꾸고 `bridge_status`로 답한다.
- 연결 프로그램은 하나만 둔다. 새 연결이 오면 서버는 이전 연결을 닫는다.
- 서버는 **가장 최근 한 장**만 기억한다. 보는 앱이 없으면 받기만 하고 버린다.
- 마지막 사진을 받은 지 `[video] stale_s`초가 지나면 "영상 끊김"으로 본다 (10.2의 `video_status`).

## 9. 사건 보고 입력 (`vision/` → 중계 서버) (v0.7)
사건 사진은 지도의 정해진 **사진 슬롯 S1~S4**(`config.photo_slots`, 3.1)에 붙어 있다.
**기본 방식 = 슬롯 촬영:** 사용자가 앱에서 슬롯으로 드론을 출동시키고, 드론이 슬롯 위에서 멈추면 연결 프로그램이
드론 위치로 슬롯 네 모서리가 화면 어디에 있는지 계산해 그 영역을 똑바로 펴서 잘라 보고한다(사진을 화면에서 "찾지" 않는다).
- 보고 조건(연결 프로그램): ① **그 프레임에서 실제로 측정한** 위치(칼만 추적 예측값만 있는 프레임은 제외 — 예측값으로 자르면 수십 px 어긋남) ② 슬롯 네 모서리가 모두 화면 안(여유 `[incident] slot_margin_px`)
  ③ 화면 속 슬롯의 짧은 변 ≥ `[incident] min_slot_px` ④ 최근 `[incident] still_s`초 동안 드론 이동 ≤ `[incident] still_cm`(호버링 중).
- 잘라낸 사진은 위쪽이 슬롯의 `up` 방향이 되게 펴서 `[incident] crop_width_px` 폭으로 만든다(작게 찍혀도 앱에서 보기 쉽게 확대).
- 조원 코드의 **사진 찾기(`photo_finder`)는 지우지 않고 남겨 둔다.** `[incident] method = "photo_finder"`로 바꾸면 그 방식으로 보고한다(나중에 시험용).
  합성 화면 시험(320×240, 고도 80cm)에서는 사진 찾기가 거의 실패했다(흑백 0/120, 컬러 1/120) — 저해상도에서는 슬롯 촬영이 기본이다.
- 두 모드(ESP32 / TT 하단) 모두 같은 방식으로 보고한다.

### 9.1 보내는 방법: HTTP POST
- 주소: `http://<서버 IP>:8000/vision/incident`
- 본문 (JSON):
```json
{
  "ts": 1763000000.4,
  "mode": "tt_down",
  "method": "slot",
  "slot": 4,
  "place": "S4",
  "x_m": 0.468, "y_m": 0.891,
  "lat": 36.3662462, "lon": 127.3603673,
  "drone": { "x_m": 0.4406, "y_m": 0.8312, "z_m": 0.7895 },
  "photo_jpeg_b64": "/9j/4AAQSkZJRg...",
  "detection": null
}
```
| 필드 | 필수 | 설명 |
|---|---|---|
| `photo_jpeg_b64` | ✅ | 잘라낸 사진을 JPEG로 만들어 base64로 바꾼 문자열. 최대 `[incident] max_photo_kb` KB(디코딩 후) |
| `ts` | | 찍은 시각 (유닉스 초). 없으면 서버가 받은 시각 |
| `mode` | | 찍은 카메라 모드 `esp32` / `tt_down` (11장). 성능 비교용으로 앱에 그대로 전달 |
| `method` | | `border`(v0.9, 검은 테두리 사진 확인, 14장) / `slot`(슬롯 촬영) / `tag`(v0.10, 경보 태그, 15장) / `tag_photo`(v0.11, 태그 옆 고정 사진, 16장) / `photo_finder`(조원 사진 찾기) |
| `crop_source` | | (v0.11) `method: "tag_photo"`일 때: `border` / `tag` |
| `tag_id` | | (v0.10) `method: "tag"`일 때 필수: 본 경보 태그 번호 (`[incident] alert_tag_ids` 안) |
| `capture_id` | | (v0.9) 서버의 촬영 요청(14.3) id 문자열. 있으면 중복 판정을 하지 않는다 |
| `slot` | | 1~4. 모르면 생략 또는 `null` |
| `place` | | 장소 설명 문자열 (예: `S4`, `S1 교육지원동 (W8)`) |
| `x_m`, `y_m` | | 사진 중심의 지도 좌표 (m). 둘 다 있어야 쓴다. 지도 밖(여유 `[vision] margin_m`)이면 `OUT_OF_BOUNDS` |
| `lat`, `lon` | | 위도·경도. 둘 다 있어야 쓴다 |
| `drone` | | 찍을 때 드론 위치 (m). `z_m`은 생략 가능 |
| `detection` | | AI 판별 결과(3.5 형식). **현재는 판별을 끄므로 생략 또는 `null`** |

- 응답: 성공 `{"ok": true, "id": "inc-3"}`, 같은 사건으로 보고 무시 `{"ok": true, "id": "inc-2", "duplicate": true}`,
  실패(HTTP 400) `{"ok": false, "error": "BAD_REQUEST" | "OUT_OF_BOUNDS" | "TOO_LARGE", "message": "한국어 설명"}`
- `pos_source`와 상관없이 항상 받는다(위치 입력과 달리 켜는 설정이 없다).
- 서버 검사(v0.7 구현): `slot`은 `[[photo_slots]]`에 있는 번호만, `method`는 `slot`/`photo_finder`만, `mode`는 `config.vision_modes` 안의 값만 받고,
  사진은 실제 JPEG인지 확인한다(아니면 `BAD_REQUEST`).
- `lat`/`lon`이 없고 `x_m`/`y_m`이 있으면 서버가 `[geo]` 네 모서리 보간으로 위도·경도를 채운다.

### 9.2 중복 보고 막기
드론이 슬롯 위에 머무는 동안 조건이 계속 맞으므로 두 곳에서 막는다.
- **연결 프로그램:** 같은 슬롯은 `[incident] report_cooldown_s`초에 한 번만 보낸다. 슬롯이 `null`(사진 찾기 방식)이면 사진 중심이 `[incident] same_place_m` 안이면 같은 사진으로 본다.
- **서버:** 같은 **카메라 모드**의 같은 `slot`(또는 `same_place_m` 안의 위치)으로 `[incident] dedup_s`초 안에 다시 오면
  (모드가 다르면 따로 기록 — 두 카메라를 같은 슬롯에서 비교하기 위해) `duplicate: true`로 응답하고 앱에 다시 알리지 않는다.

## 10. 앱이 쓰는 HTTP·영상 통로 (v0.7)

### 10.1 사건 사진: `GET /incidents/{id}/photo.jpg`
- `http://<서버 IP>:8000/incidents/inc-3/photo.jpg` → JPEG. 없는 id(서버 재시작 등)면 HTTP 404 `{"ok": false, "error": "NOT_FOUND", ...}`.
- Flutter web(다른 포트)에서도 읽을 수 있도록 서버는 이 응답에 `Access-Control-Allow-Origin: *`를 붙인다.

### 10.2 실시간 영상: `ws://<서버 IP>:8000/ws/video`
- 앱이 **영상 화면을 열 때만** 연결하고, 화면을 닫으면 끊는다 (데이터 절약).
- 서버 → 앱:
  - **바이너리 메시지 = JPEG 한 장.** 앱은 받은 순서대로 바꿔 보여 준다(최신 한 장만 표시).
  - 텍스트 메시지 `{"type": "video_status", "live": false, "message": "카메라 영상이 없습니다"}` — 연결 직후 1회, 그리고 영상이 끊기거나(`stale_s`) 다시 들어올 때(`live: true`).
- 서버는 앱 하나당 초당 `[video] max_fps`장까지만 보낸다. 앱이 느려 밀리면 오래된 장은 버리고 최신 장을 보낸다.
  한 장을 5초 넘게 받아 가지 못하는 앱은 연결을 끊는다(앱은 다시 연결한다).
- 앱 → 서버: 보내는 메시지 없음.
- 앱은 사건을 `id@ts`로 구별한다(서버 재시작 후 같은 `inc-1`이 다시 나와도 새 사건으로 보이게). 연결 직후의 `incidents` 목록은 배지만 갱신하고 알림은 띄우지 않는다. 명령권과 관계없이 연결된 앱은 모두 볼 수 있고, 생존 신호(4.2)와도 무관하다.
- 영상은 드론 비행 안전 기능과 별개다. 영상 연결이 끊겨도 비행에는 영향이 없다.

## 11. 위치 추적 모드 전환: ESP32 카메라 ⇄ TT 하단 카메라 (v0.7)
실제 시연 후 성능을 비교하기 위해 **앱에서 위치 추적 카메라를 바꿀 수 있다.** 두 방식을 **동시에 쓰지 않는다**(값이 섞여 위치가 꼬이지 않도록).

| 모드 | 카메라 | 영상 경로 | 위치 계산 (조원 코드) |
|---|---|---|---|
| `esp32` | 드론에 단 XIAO ESP32 카메라 (컬러) | XIAO → Wi-Fi(MJPEG) → 연결 프로그램 | `localization_app`: 건물·도로 색 정합 + AprilTag 융합, 칼만 추적 |
| `tt_down` | TT 내장 하단 카메라 (**흑백 320×240**) | TT → UDP 11111(H.264) → 연결 프로그램 | `incident_detection`: AprilTag 위치(흑백 전용), 칼만 추적 |

- 처음 모드: `[bridge] default_mode`. 서버가 기억하고, 앱이 바꾼다(4.1 `set_vision_mode`).
- **바꾸는 순서 (서버)**
  1. 명령권 앱의 `set_vision_mode`를 받는다. 드론이 `idle` 또는 `hovering`일 때(비상정지 뒤 바닥에 있을 때 포함)만 받고, 그 밖(이동·이착륙·귀환 중)이면 `BUSY`.
  2. 서버의 모드를 바꾸고 **마지막 카메라 위치를 버린다**(이전 모드 값이 남지 않게). 새 값이 올 때까지는 명령 누적 추정(`estimate`)으로 이어 간다.
  3. 연결 프로그램에 `vision_mode`를 보낸다(8장).
  4. 실제 드론(`real`)이면 `tt_down`일 때 TT에 `downvision 1` → `streamon`(하단 카메라로 먼저 전환한 뒤 영상 켜기), `esp32`일 때 `streamoff`를 보낸다.
     (TT 영상은 UDP 11111로 노트북에 오며 **연결 프로그램이 받는다.** 서버는 영상을 받지 않는다 — 포트는 한 프로그램만 쓸 수 있다.)
     카메라 명령은 뒤에서 보내므로 `ack`는 바로 `ok`이고(모드는 바뀜), TT가 실패를 돌려주면 `CMD_FAILED` event로 알린다. 서버를 켤 때·드론이 연결될 때도 현재 모드에 맞게 보낸다.
  5. `state.vision`에 새 모드를 표시한다.
- **값이 섞이지 않게:** `POST /vision/pose`·`/vision/incident`에 `mode`를 넣어 보낸다. 서버의 현재 모드와 다르면
  위치는 `WRONG_MODE`(HTTP 400)로 거부하고, 사건 보고는 받되 `mode`를 그대로 기록한다(어느 카메라로 찍었는지 남기기 위해).
- 시뮬레이터(`sim`)·가짜 드론(`mock`)에는 실제 카메라가 없다. 연결 프로그램의 **합성 카메라**(12장)로 시험한다.

## 12. 시험용 합성 카메라 (`mock`/`sim` 전용) (v0.7)
Unity 시뮬레이터는 바닥에 인쇄 지도·AprilTag가 없는 3D 캠퍼스라 위치 인식을 시험할 수 없다.
그래서 연결 프로그램은 조원 지도 그림(`map_with_tags*.png`)에서 **드론 참값 위치에서 보이는 화면을 직접 그려** 카메라 대신 쓴다.
- `esp32` 모드: 컬러 640×480(또는 설정값), `tt_down` 모드: 흑백 320×240 — 실제 카메라와 같은 크기·색으로 만든다.
- 참값 위치: `GET http://<서버 IP>:8000/sim/truth` → `{"ok": true, "x_m": 1.53, "y_m": 0.70, "z_m": 0.80, "yaw_deg": 0.0}`
  (`mock`은 가짜 드론의 실제 위치, `sim`은 시뮬레이터 참값을 지도 좌표로 바꾼 값). `yaw_deg`는 2장 기준(지도 위쪽 0°, 시계 +).
  `real`에서는 `{"ok": false, "error": "BAD_REQUEST"}`, `sim`에서 아직 시뮬레이터 상태를 못 읽었으면 `NOT_CONNECTED`.
- 합성 화면 기본 그림은 태그와 예시 사건 사진이 함께 있는 `map_with_photos(_gray).png`다(슬롯 촬영까지 시험되도록).
  이 값은 **합성 카메라 그리기에만** 쓴다. 서버 위치(`state.pos`)는 여전히 연결 프로그램이 계산해 보낸 값이다.

## 13. 차(UGV, 미니 경찰차) 제어 (v0.8)

조원 `police-car-controller`(PWA, Web Bluetooth)가 차에 보내던 **BLE 명령을 서버가 대신** 보낸다. 차 펌웨어는 바꾸지 않는다.
앱은 지금처럼 서버에만 연결한다. 설정: `config/settings.toml` `[car]`, 실행: `run_server.bat real --vision --car ble|mock|off`.

```
앱 ──ws /ws (car_* 명령, car_drive)──▶ 서버 ──BLE (한 줄 JSON, 18바이트씩)──▶ 차 ESP32-CAM (BLE 이름 PoliceCar-XIAO, 중계만)
                                                                                     ──UART──▶ OpenRB-150 (주행·경로·STATUS)
vision/ ──POST /vision/ugv (드론이 본 UGV 태그의 지도 위치)──▶ 서버 ◀──BLE STATUS (엔코더 위치)── 차
```

**차 위치:** 드론 하단 카메라가 UGV 윗면 태그를 보면 그 지도 위치를 쓰고(`pos_source = "vision"`), 그 순간의 차 엔코더 값과 짝지어
"엔코더 좌표 → 지도 좌표" 기준점을 잡는다. 드론이 못 보는 동안은 기준점 + 지금 엔코더 값(`"odom"`). 한 번도 못 봤으면 위치 없음.
차 엔코더 값이 한 번에 `odom_jump_mm` 넘게 바뀌면(차 재시작·원점 재설정) 기준점을 버리고 `CAR_POSITION_LOST`를 알린다.
**출발 지점 기준점 (2026-11-30, `[car] start_auto`):** 서버를 켠 뒤 차와 처음 연결돼 받은 STATUS의 엔코더 위치가 원점 근처(`start_odom_tol_mm`)면,
차가 출발 지점(`start_cm`, 기본 정문)에 `start_yaw_deg` 방향으로 놓여 있다고 보고 기준점을 잡는다(`CAR_START_POSITION`) → **드론이 차를 못 봐도 경로 주행 가능**
(`pos_source = "odom"`). 이미 움직였으면 잡지 않는다(`CAR_START_SKIPPED`). 서버를 켠 뒤 한 번만. 드론이 차를 보면 그 위치로 바로잡힌다.
이 기준점에는 `route_anchor_max_s`가 아니라 `start_anchor_max_s`(0 = 제한 없음)를 쓴다.

### 13.1 `config.car`
```json
"car": {"link": "ble", "max_speed_mm_s": 100, "max_omega_rad_s": 1.5, "route_speed_mm_s": 60,
        "max_points": 15, "map_margin_cm": 5}
```
- 차 기능이 꺼져 있으면(`[car] mode = "off"`) `"car": null` → 앱은 차 버튼을 숨긴다. `max_points`는 출발 위치를 뺀 경로점 수.

### 13.2 앱 → 서버
| 메시지 | 내용 | 응답 |
|---|---|---|
| `{"type":"cmd","id":..,"cmd":"car_route","points_cm":[[x,y],...],"speed_mm_s":60}` | 지도 cm 경로점(출발 위치 제외)으로 출발. 서버가 `STOP` → `RESET_ODOM`(지금 자리를 엔코더 원점으로) → 원점 근처 `STATUS` 확인 → `SET_ROUTE`(P0 = `[0,0]`, 나머지는 기준점으로 바꾼 엔코더 mm) → `START`. 펌웨어는 첫 점이 원점에서 50mm 넘게 떨어진 경로를 조용히 버리기 때문 | ack (약 0.3~1초 뒤) |
| `{"type":"cmd","id":..,"cmd":"car_stop"}` | 정지 (경로·조이스틱 모두) | ack |
| `{"type":"cmd","id":..,"cmd":"car_estop"}` / `"car_clear_estop"` | 비상정지 / 해제. 비상정지 중에는 `car_route`를 거부하고 `car_drive`를 보내지 않는다 | ack |
| `{"type":"car_drive","v_mm_s":50,"omega_rad_s":-0.3}` | 조이스틱 (0.12초마다, **응답 없음**). 위 = +v, 왼쪽 = +ω. 서버가 `max_*`로 자른다 | 없음 |

- 명령권 앱만 보낼 수 있다(1장). 명령권이 아닌 앱의 `car_drive`는 무시한다.
- `car_route` 오류: `CAR_NO_RESPONSE`(차가 `reset_wait_s` 안에 원점 재설정을 알리지 않음 — 경로는 보내지 않음), `CAR_NOT_CONNECTED`(BLE 연결 안 됨), `CAR_NO_POSITION`(차 위치 모름: 드론이 차를 못 봤고 출발 지점 기준점도 없음), `CAR_POSITION_OLD`(마지막 인식이
  `route_anchor_max_s`보다 오래됨), `CAR_ESTOP`, `OUT_OF_BOUNDS`(지도 가장자리 `map_margin_cm` 밖), `BAD_REQUEST`(점 개수·형식).
- **안전:** `car_drive`가 `drive_timeout_s`(0.5초) 끊기면 서버가 `STOP`. 앱 ping이 `link_timeout_s` 끊기거나 앱이 모두 나가면 움직이는 차를 `STOP`
  (`CAR_LINK_LOST_STOP`). 명령권 앱이 바뀌면 조이스틱 주행을 `STOP`. 드론 비상정지는 차와 무관하다.

### 13.3 `state.car` (3.2 `state`에 추가)
```json
"car": {"connected": true, "link_message": "연결됨: PoliceCar-XIAO", "state": "RUNNING",
        "pos": {"x_cm": 132.9, "y_cm": 78.5, "yaw_deg": 1.6}, "pos_source": "vision", "seen_age_s": 0.3,
        "route": {"points_cm": [[132.9, 78.5], [120, 110], [90, 110]], "wp": 1, "n": 3}, "driving": false}
```
- `state`: 차 펌웨어(OpenRB) 상태 그대로: READY · MANUAL · ROUTE_READY(경로 있음, 대기) · **RUNNING**(경로 주행) · ESTOP · MOTOR_ERROR · LINK_LOST(ESP32-CAM 심장박동 0.6초 끊김). 연결 안 됨이면 null.
- `pos_source`: `vision` | `odom` | null. `seen_age_s`: 드론이 마지막으로 차를 인식한 뒤 지난 초.
- `route`: 서버가 보낸 경로(지도 cm, 첫 점 = 출발 위치). `wp` = 차가 향하는 점 번호(첫 점 포함 번호, 1부터). 차가 RUNNING에서 벗어나면(경로 끝 = ROUTE_READY, 또는 정지) null.
- 이벤트: `CAR_CONNECTED` · `CAR_DISCONNECTED` · `CAR_LOCATED`(처음 인식) · `CAR_START_POSITION`·`CAR_START_SKIPPED`(출발 지점 기준점, 2026-11-30) · `CAR_POSITION_LOST` · `CAR_ESTOP` · `CAR_ERROR`(ESP32-CAM이 보낸 ERROR, 예: `BLE_COMMAND_TOO_LONG`) · `CAR_LINK_LOST_STOP` · `CAR_ROUTE_DONE`(경로 끝 도착) · `CAR_ROUTE_NOT_STARTED`(START 뒤 `route_start_timeout_s` 안에 RUNNING이 안 됨 — 펌웨어는 거부해도 오류를 안 보냄).
- 펌웨어 쪽 안전장치(참고): BLE가 끊기면 ESP32-CAM이 STOP, `DRIVE`가 0.3초 끊기면 OpenRB가 정지, ESP32-CAM 심장박동이 0.6초 끊기면 OpenRB가 정지.

### 13.4 `vision/` → 서버: `POST /vision/ugv`
```json
{"x_m": 1.202, "y_m": 0.715, "yaw_deg": 1.0, "ts": 1795590923.98, "mode": "tt_down", "forward_m": 0.12, "right_m": 0.0}
```
- 지도 m(7.1과 같은 좌표), `yaw_deg` = UGV 앞쪽(태그 ▲)의 지도 방향(위쪽 0·시계 +). `forward_m`·`right_m`은 참고용(드론 기준 상대 위치).
- `vision/`은 **그 장에서 드론 위치를 실제로 측정했고**, 추정 태그 높이가 `[ugv] height_cm`과 `max_height_err_cm` 안에서 맞을 때만 보낸다
  (이륙·하강 중 드론 위치가 늦게 따라와 십수 cm 틀린 값이 나왔음). 빈도 상한 `[bridge] pose_send_hz`.
- 오류: `BAD_REQUEST`(숫자 없음, 차 기능 꺼짐), `OUT_OF_BOUNDS`.
- `GET /sim/truth`(12장)는 가짜 차가 있으면 `"ugv": {"x_m","y_m","yaw_deg"}`도 준다 → 합성 카메라가 그 자리에 UGV 태그를 그린다.

### 13.5 드론이 차 따라가기 (`follow_start`, 2026-11-25, 실물 미시험)
```
vision/ ──POST /vision/ugv_rel (드론 기준 차 위치, m)──▶ 서버 Controller ──rc 속도 (0.1초마다)──▶ 드론
앱 ──cmd follow_start──▶ mode = following            앱 ──cmd stop──▶ 호버링
```
**입력** `POST /vision/ugv_rel`:
```json
{"forward_m": 0.21, "right_m": -0.03, "rel_yaw_deg": 12.0, "ts": 1795590923.98, "mode": "tt_down"}
```
- `forward_m`·`right_m` = 드론 하단 카메라가 본 차 태그의 **드론 기준** 위치(앞 +, 오른쪽 +), `rel_yaw_deg` = 차 앞쪽 − 드론 앞쪽(시계 +).
- 13.4와 달리 **드론의 지도 위치를 몰라도 보낸다**(바닥 지도 태그가 안 보여도 따라갈 수 있게). 빈도 상한 `[bridge] pose_send_hz`.
- 오류: `BAD_REQUEST`(숫자 없음), `OUT_OF_BOUNDS`(드론에서 3m 넘게 떨어진 값).

**서버 동작** (`[follow]`, 거리는 `[ugv] follow_distance_cm`):
- 목표 = 차 뒤 `follow_distance_cm` 지점(드론 기준). 속도 = 목표까지 거리 × `gain_per_s`, 상한 `max_speed_cm_s`, `deadband_cm` 안이면 0. 고도·기수는 그대로.
- 드론 속도 명령은 TT `rc`(실제 TT: rc 값 = cm/s × `[real] rc_per_cm_s`). 지나간 속도만큼 추정 위치도 옮긴다.
- 관측 사이(5Hz)에는 드론이 보낸 속도로 움직인 만큼 빼서 계산한다(지연 보정, 기수 고정이라 드론 기준 좌표가 유지됨).
- 차를 `lost_s` 동안 못 보면 **마지막으로 본 차 위치 쪽으로**(그 뒤 드론이 움직인 만큼 빼고) 최대 `max_speed_cm_s` × `coast_scale`로 간다 — 차는 보통 화면 가장자리로 빠져나가므로. `coast_s`까지 못 찾으면 멈추고 호버링 + `UGV_LOST`.
- 지금 속도로 `edge_lookahead_s` 뒤 위치가 지도 경계·`max_radius_cm`·금지 구역 밖이면 속도 0 + `FOLLOW_EDGE`(한 번).
- `stop`·`land`·`emergency`·`goto`·`return_home`·앱 끊김 자동 착륙은 따라가기를 취소하고 먼저 처리한다(멈출 때 `rc 0 0 0 0`).

## 14. 검은 테두리 사진 확인 + LLM 판별 (v0.9, 2026-11-30, 실물 미시험)
S1~S4 슬롯 촬영(9장)을 대신한다(`[incident] method = "border"`). 설정은 `config/settings.toml` `[inspect]`·`[incident]`.
```
앱 cmd goto ─▶ 서버 (감지 켬)            vision/ ──POST /vision/photo_rel (드론 기준 사진 위치)──▶ 서버
                                          서버: 출동 취소 → 미션 '사진 확인' (mode inspecting, rc 속도)
                                               중심 맞춤 → 회전(cw/ccw) → 촬영 높이까지 하강 → settle_s 유지
서버 ══ws /vision/video: {"type":"photo_capture"}══▶ vision/ ──POST /vision/incident (capture_id, 안쪽 13×19cm)──▶ 서버
서버 ──incident (detection_status: pending)──▶ 앱      서버 ──LLM(OpenAI)──▶ incident_update (detection)──▶ 앱
서버: 비행 고도(default_alt_cm)로 올라가 호버링 (INSPECT_DONE)
```

### 14.1 사진 (인쇄물)
- 안쪽 사진 **13×19cm** + 검은 테두리 **2cm**씩 = 바깥 **17×23cm**. 바닥(지도 위)에 평평하게 놓는다.
- 테두리는 네 변 두께가 같아 사진의 위아래를 알 수 없다 → **위아래는 LLM이 사진 내용으로 판단한다**(2026-11-30 사용자 결정, 14.5). 놓는 방향 약속은 없다.

### 14.2 `vision/` → 서버: `POST /vision/photo_rel`
테두리가 보이는 장마다(빈도 상한 `[bridge] pose_send_hz`) 보낸다. 드론 지도 위치를 몰라도 보낸다.
```json
{"forward_m": 0.12, "right_m": -0.03, "height_m": 0.48, "rel_yaw_deg": 8.0,
 "x_m": 0.468, "y_m": 0.891, "full_view": true, "ts": 1795590923.98, "mode": "tt_down"}
```
| 필드 | 필수 | 설명 |
|---|---|---|
| `forward_m`, `right_m` | ✅ | 사진(바깥 테두리) 중심의 **드론 기준** 수평 위치 (앞 +, 오른쪽 +, m). 카메라 장착 각도(`[bridge] *_mount_yaw_deg`)를 반영한 값 |
| `height_m` | ✅ | 카메라에서 사진 면까지 높이 (m). 크기를 아는 사각형(17×23cm)으로 계산 |
| `rel_yaw_deg` | ✅ | 드론 앞쪽에서 **사진 긴 변(축)**까지의 각도, 시계 +, **−90 < 값 ≤ 90** (축이라 180° 차이는 같은 것). 서버는 이만큼 돌면 긴 변이 드론 앞뒤 축과 나란해진다 |
| `x_m`, `y_m` | | 사진 중심의 지도 좌표 (그 장에서 드론 위치를 **측정**했을 때만) |
| `full_view` | | 바깥 테두리 네 모서리가 모두 화면 안(`[inspect] edge_margin_px`)인지. 없으면 true로 본다 |
| `ts`, `mode` | | 찍은 시각(유닉스 초), 카메라 모드 |
- 응답: `{"ok": true, "trigger": false}` (`trigger: true` = 이 관측으로 사진 확인을 시작함). 실패(HTTP 400) `BAD_REQUEST`(숫자 없음·`rel_yaw_deg` 범위 밖), `OUT_OF_BOUNDS`(드론에서 3m 넘게, 높이 0 이하 또는 3m 초과).
- 서버는 `[inspect] enabled`가 꺼져 있어도 받기만 하고(마지막 값 보관) 시작하지 않는다.

### 14.3 서버 동작 (`Controller._m_inspect`, mode `inspecting`)
- **감지 켜짐(armed):** `goto` 명령이 접수되면 켜진다. 사진 확인을 시작하면, 또는 `stop`·`land`·`return_home`·`follow_start`·`takeoff`·`emergency`·앱 끊김 자동 착륙이 오면 꺼진다.
  도착 뒤 호버링 중에도 다음 명령 전까지 켜져 있다. 이륙·초기 정렬 중(`taking_off`)에는 시작하지 않는다.
- **방금 본 사진 건너뛰기:** 최근 `[inspect] revisit_s` 안에 확인한 사진에서 `revisit_cm` 안의 사진은 다시 시작하지 않는다(확인한 사진 위에서 다른 곳으로 출동할 때 같은 사진에 또 멈추지 않게). 단 출동 목표가 그 사진 근처면 다시 확인한다. 사진 위치는 `x_m`/`y_m`, 없으면 서버의 드론 위치 + 드론 기준 위치.
- **시작:** 켜져 있고 mode가 `moving`/`hovering`일 때 `[inspect] trigger_window_s` 안에 `trigger_min_obs`번 관측되면 출동 미션을 취소하고 `PHOTO_FOUND` 후 사진 확인 미션을 시작한다. `state.target`은 사진 위치(알면) 또는 `null`.
- **정렬** (`period_s`마다 `set_velocity`, 관측 사이에는 보낸 속도만큼 빼서 지연 보정 — 13.5와 같은 방법):
  1. 수평: 속도 = 사진 중심까지 거리 × `gain_per_s`(상한 `max_speed_cm_s`). 지도 경계·반경 보호(13.5 `FOLLOW_EDGE`와 같은 검사)는 그대로.
  2. 회전: 중심이 `center_tol_cm` × 2 안에 들어오고 `|rel_yaw_deg| > yaw_tol_deg`이면 속도 0으로 멈추고 `rotate_by(rel_yaw_deg)`(TT `cw`/`ccw`). 회전 뒤 `rotate_settle_s` 동안 들어온 관측은 버린다(회전 전 화면 값이 늦게 도착).
  3. 높이: 방향이 맞으면 목표 높이(아래)까지 상하 속도 = 차 × `vz_gain_per_s`(상한 `max_vz_cm_s`). 높이는 `height_m`(없으면 드론 고도).
  4. 중심 `center_tol_cm`·방향 `yaw_tol_deg`·높이 `alt_tol_cm`·`full_view`가 `settle_s` 동안 계속 맞으면 속도 0 → 촬영 요청.
- **촬영 높이:** 바깥 17×23cm가 화면의 `fill_frac`을 채우는 카메라 높이. 긴 변이 드론 앞뒤 축이므로 화면의 어느 변에 놓이는지는 카메라 장착 각도로 정한다(TT 하단 −90° → 긴 변이 화면 가로 320px, 시야각 `[bridge] tt_hfov_deg`).
  `max(계산값, [inspect] min_alt_cm, [limits] min_alt_cm)`. 지금 설정(75.5°, 0.8)은 계산값 약 19cm → **30cm**.
- **놓침:** `lost_s` 동안 관측이 없으면 마지막으로 본 사진 위치 쪽으로 속도 × `coast_scale`, `coast_s`까지 못 찾으면 포기(`PHOTO_LOST`).
  발견부터 `align_timeout_s`가 지나면 포기(`INSPECT_TIMEOUT`).
- **촬영 요청:** 서버 → vision `ws /vision/video` 텍스트 `{"type": "photo_capture", "id": "cap-3"}`.
  vision은 `[inspect] capture_wait_s` 안에 테두리가 화면에 다 보이는 장을 골라 안쪽 13×19cm(`crop_include_border`면 바깥 17×23)를 펴서
  **세로로 긴 사진**(폭 `[incident] crop_width_px`)으로 만들고, 9장 `POST /vision/incident`에 `"method": "border"`, `"capture_id": "cap-3"`을 넣어 보낸다(`slot`·`place`는 `null`).
  위쪽 방향(임시, 거꾸로일 수 있음 — LLM이 판단): 그 장에서 드론 지도 방향을 알면 지도 위쪽(+y)에 가까운 쪽, 모르면 드론 앞쪽에 가까운 쪽.
  서버가 `capture_timeout_s` 안에 그 `capture_id`의 사건을 못 받으면 `PHOTO_CAPTURE_FAILED`.
  촬영 높이(30cm)에서는 바닥 태그가 안 보여 `x_m`/`y_m`이 없을 수 있다 → 서버가 정렬 중 마지막으로 잰 사진 지도 위치(`align_timeout_s` 안), 그것도 없으면 드론 위치로 채운다.
- **끝:** 성공·포기 모두 속도 0 → 비행 고도(`default_alt_cm`)로 올라가 호버링(mode `hovering`), 성공이면 `INSPECT_DONE`. 원래 출동 목표로는 가지 않는다(사용자 결정).
- `stop`·`land`·`emergency`·`goto`·`return_home`·앱 끊김 자동 착륙은 이 미션을 취소하고 먼저 처리한다(멈출 때 `rc 0 0 0 0`).

### 14.4 event 코드 (v0.9)
| code | level | 의미 |
|---|---|---|
| `PHOTO_FOUND` | info | 출동 중 검은 테두리 사진 발견 → 멈추고 정렬 시작 |
| `PHOTO_LOST` | warn | 정렬 중 사진을 `coast_s` 동안 못 봐서 포기, 비행 고도로 올라가 호버링 |
| `INSPECT_TIMEOUT` | warn | `align_timeout_s` 안에 정렬을 못 끝내 포기 |
| `PHOTO_CAPTURE_FAILED` | warn | 촬영 요청 뒤 `capture_timeout_s` 안에 사진이 오지 않음 |
| `INSPECT_DONE` | info | 촬영·보고 완료, 비행 고도로 올라가 호버링 |
| `DETECT_DONE` | info/warn | LLM 판별 결과 요약 (이상 있음이면 warn, 예: "사건 판별: fire (긴급도 high) — 건물 앞에서 연기가 난다") |
| `DETECT_FAILED` | warn | LLM 판별 실패 (API 키 없음·예산 초과·시간 초과 등, 한국어 이유) |

### 14.5 서버 → 앱: LLM 판별 결과 `incident_update`
- `[incident] detect = true`이면 사건을 받는 즉시 `incident`(3.5)를 `detection_status: "pending"`으로 보내고, 서버가 LLM(`detect_backend`)에 사진을 보낸다.
- 결과가 오면 **모든 앱**에 같은 사건 전체를 다시 보낸다(`id`·`ts`는 그대로 → 앱은 `id@ts`로 찾아 바꾼다):
```json
{ "type": "incident_update", "incident": { "id": "inc-3", "...": "3.5와 같은 형식",
  "detection_status": "done", "detection_error": null,
  "detection": { "observations": "...", "image_quality": "good", "is_abnormal": true, "category": "fire",
                 "urgency": "high", "needs_human_review": false, "description": "...", "model": "gpt-6-luna" } } }
```
- 실패면 `detection_status: "failed"`, `detection: null`, `detection_error: "OpenAI API 키가 없습니다 (server/.env)"` 같은 한국어 이유.
- `detection` 필드는 조원 `LLM_detects/schema.py`의 `Detection` + `model`. `observations`·`description`은 `[incident] llm_language`(한국어), `category`·`urgency`는 영어.
- `incidents` 목록(3.6)도 최신 판별 상태를 담는다.
- **사진 위아래:** 프롬프트에 "사진이 거꾸로(180°) 보일 수 있으니 내용으로 위쪽을 먼저 판단하라"는 단락을 넣는다(조원 프롬프트에 추가).
- **LLM 호출:** OpenAI Responses API + Structured Outputs(조원 코드 그대로). 키는 환경 변수 → `server/.env` → 저장소 맨 위 `.env`의 `OPENAI_API_KEY`(**git에 올리지 않는다**).
  호출마다 비용을 `server/logs/llm_spend.csv`에 적고, 합계가 `[incident] llm_stop_at_usd`에 닿으면 더 부르지 않는다(`DETECT_FAILED`).
  `detect_backend = "fake"`는 API 없이 정해진 가짜 결과(시험·시연용, `model: "fake"`).

## 15. 사건 경보 모드 3가지 — 앱 설정에서 선택 (v0.10, 2026-11-30)
| 앱 표시 | `mode` 값 | 동작 | LLM |
|---|---|---|---|
| mode 1 검은 테두리 사진 | `border` | 출동 중 검은 테두리 사진을 보면 멈춰 정렬·촬영 (14장) | ✅ (`[incident] detect`) |
| mode 2 S1~S4 슬롯 | `slot` | 슬롯 S1~S4 위에서 호버링하면 슬롯 영역을 잘라 경보 (9장) | ❌ |
| mode 3 경보 태그 | `tag` | 지도 태그 중 `[incident] alert_tag_ids`(기본 0·4·16·19)를 보면 **멈추고 호버링** + 경보 | ❌ |
- 서버를 켰을 때의 모드 = `[incident] method`. 서버 메모리에만 둔다(다시 켜면 설정값).
- LLM은 mode 1 사진에만 쓴다(사용자 결정). mode 2·3 사건은 `detection_status: "off"`.

### 15.1 앱 ⇄ 서버
- `config`에 추가: `"incident_modes": ["border", "slot", "tag"]`, `"alert_tags": [{"id": 0, "x_cm": 20.8, "y_cm": 241.4}, ...]`(지도 태그 위치, 모르면 `x_cm`·`y_cm` null). `photo_slots`는 항상 전체.
- `state`에 추가: `"incident_mode": "border"`.
- 명령 `{"type":"cmd","id":"c-9","cmd":"set_incident_mode","mode":"tag"}`:
  - 착지(`idle`)·호버링(`hovering`)·비상정지 후 바닥에서만. 아니면 `BUSY`("착지 상태나 호버링 중에만 경보 모드를 바꿀 수 있습니다"). 목록에 없는 값이면 `BAD_REQUEST`.
  - 바꾸면: mode 1 감지 켜짐(14.3 armed)을 끄고, 연결 프로그램에 알린다. **다른 모드로 바뀔 때만** mode 3 '이미 알린 태그' 기록을 비운다(같은 모드를 다시 고르면 그대로 — 서버·vision 같은 규칙).
- 앱 화면: 설정에서 세 모드 중 하나를 고른다(현재 값 = `state.incident_mode`). 지도에는 mode 2면 슬롯, mode 3이면 경보 태그를 표시한다.

### 15.2 서버 → 연결 프로그램
- `ws /vision/video` 텍스트 `{"type": "incident_mode", "mode": "tag", "alert_tag_ids": [0, 4, 16, 19]}` — 연결 직후 1회, 바뀔 때마다.
- 연결 프로그램은 다음 장부터 그 모드의 보고만 한다: `border` = 14장(`photo_rel`·`photo_capture`), `slot` = 9장 슬롯 촬영, `tag` = 아래.

### 15.3 mode 3: 경보 태그
- **연결 프로그램:** 화면 **전체**에서 찾은 태그(위치 계산용 가운데 영역 제한 `tt_tag_roi`와 무관) 중 `alert_tag_ids`가 있으면 9.1 `POST /vision/incident`:
  `{"method": "tag", "tag_id": 4, "photo_jpeg_b64": <그 장 전체(앱 영상과 같은 방향)>, "x_m"/"y_m": 태그의 지도 위치, "drone": ..., "mode": ..., "ts": ...}`.
  같은 태그는 `[incident] report_cooldown_s`에 한 번만 보낸다.
- **서버:**
  - 지금 모드가 `tag`가 아니거나 `tag_id`가 `alert_tag_ids`에 없으면 저장·알림 없이 `{"ok": true, "ignored": "MODE"}` / `BAD_REQUEST`.
  - 그 태그를 이미 알렸으면(서버를 켠 뒤 한 번만, 다른 모드를 거쳐 돌아오면 초기화) `{"ok": true, "id": <처음 사건 id>, "duplicate": true}`.
  - 처음이면 사건 저장·`incident` 전송 + event `TAG_ALERT`(warn, "경보 태그 n번 인식: …"). 드론이 비행 중이고 mode가 `moving`·`returning`·`following`이면
    **진행 중 미션을 취소하고 호버링**한다(`hovering`이면 그대로). 이륙·정렬(`taking_off`)·착륙·비상정지·사진 확인(`inspecting`) 중에는 멈추지 않고 알리기만 한다.
  - 다음 명령(출동·귀환 등)은 사용자가 내린다. 이미 알린 태그는 다시 멈추게 하지 않는다.

## 16. mode 4: 태그 옆 고정 사진 확인 (v0.11, 2026-12-02)
2026-12-02 실물에서 mode 1(출동 중 아무 데서나 검은 테두리 찾기)의 인식률이 낮아, **사진을 지도 태그 옆에 고정**하고 태그로 위치를 알고 가는 모드를 더한다.
설정 `[tag_photo]`, 사진 크기는 `[inspect]`.

### 16.1 사진 배치와 계산 (서버)
- 사진(바깥 17×23cm)을 `[tag_photo] anchor_tag_id`(기본 6) 태그 인쇄물(50mm)의 **윗변**(태그 무늬 위쪽, 태그 지도 `corners_xy_m`의 TL→TR 변 쪽)에
  `gap_cm` 띄워(기본 0, 맞닿음) **세로로**(긴 변이 태그에서 멀어지는 방향) 붙인다. 6번 태그는 지도에서 반시계 약 32° 돌아 있어 사진도 같이 돈다.
- 태그 위쪽 단위벡터 `u` = (TL·TR 가운데) − (BL·BR 가운데) 정규화. 사진 중심 = 태그 중심 + `u` × (인쇄물/2 + `gap_cm` + 23/2).
  긴 변 방향 `axis_deg` = `u`의 지도 yaw(위쪽 0°, 시계 +). 네 모서리(바깥 테두리) = 위쪽(태그에서 먼 쪽) 왼쪽부터 시계 방향 TL·TR·BR·BL.
- `config`에 추가: `"tag_photo": {"anchor_tag_id": 6, "center_cm": {"x_cm": .., "y_cm": ..}, "axis_deg": .., "corners_cm": [[x, y] × 4]}` (태그 지도에 없으면 `null`).
  `incident_modes`에 `"tag_photo"` 추가.

### 16.2 앱 ⇄ 서버
- 설정의 '사건 경보 모드'에 **mode 4 · 태그 옆 고정 사진 (AI 판별)** (`tag_photo`). 지도에 사진 자리(`config.tag_photo.corners_cm`)를 그린다.
- mode 4일 때 지도 화면에 **'사진 확인'** 버튼 → `{"type":"cmd","id":"c-1","cmd":"photo_check"}`.
  - 거부: 모드가 `tag_photo`가 아니면 `BAD_REQUEST`("설정에서 mode 4를 고르세요"), `config.tag_photo` 없음 `BAD_REQUEST`, 연결 안 됨 `NOT_CONNECTED`,
    착륙·비상정지 중 `BUSY`, 이륙 중(`taking_off`) `BUSY`, 사진 확인 중(`inspecting`)이면 무시(이미 진행 중), 배터리 부족 `LOW_BATTERY`. 사진 위치가 지도 경계·반경 밖이면 `check_target` 오류.
  - 착지 상태면 이륙(+초기 정렬)부터 한다. 출동·귀환·따라가기 중이면 그것을 취소하고 시작한다.

### 16.3 서버 미션 `_m_tag_photo` (mode `inspecting`)
1. `PHOTO_CHECK_START` → (착지면 이륙·초기 정렬) → 사진 중심으로 `move_to`(비행 고도) → 드론 앞뒤 축을 사진 긴 변에 맞춰 회전(`rotate_by`).
2. **정렬**(14.3과 같은 rc 루프·허용 오차·촬영 높이 `inspect_alt_cm`): 관측 = 둘 중 하나
   - **테두리:** `POST /vision/photo_rel`(14.2)이 `lost_s` 안에 왔고, 태그 기준 관측과 `border_max_offset_cm` 안이면(태그 기준이 없으면 그냥) 테두리 값.
   - **태그 기준:** 그 밖이면 최근 카메라 위치(측정값, `tag_fix_max_age_s` 안, `/vision/pose`)와 방향으로 계산한 사진의 드론 기준 위치. 높이는 드론 고도.
   - 처음으로 태그 기준만 쓰게 되면 `PHOTO_CHECK_TAG_ONLY`(info, 한 번). 둘 다 없으면 14.3의 놓침(`lost_s`/`coast_s` → `PHOTO_LOST`).
3. **촬영 요청**(14.3 `photo_capture`)에 `"expected": {"center_m": [x, y], "corners_m": [[x, y] × 4], "axis_deg": ..}`(16.1, m)를 넣는다.
   연결 프로그램은 테두리가 화면에 다 보이고 그 중심이 `expected`에서 `border_max_offset_cm` 안이면 테두리로, 아니면 그 장의 **측정된** 드론 자세로
   `corners_m`을 화면에 투영해 잘라(14.3과 같은 세로 사진) `POST /vision/incident`에 `"method": "tag_photo"`, `"crop_source": "border" | "tag"`, `capture_id`를 넣어 보낸다.
   둘 다 안 되면 보내지 않는다(서버 `PHOTO_CAPTURE_FAILED`).
4. 사건 → LLM 판별(14.5, mode 4도 LLM 사용) → 비행 고도로 올라가 호버링, `INSPECT_DONE`. stop·land·emergency·goto·앱 끊김 착륙이 먼저인 것은 같다.
- 연결 프로그램은 `tag_photo` 모드에서 `border` 모드와 같이 테두리를 찾아 `photo_rel`을 보낸다(출동 중 자동 시작은 서버가 하지 않음 — 버튼으로만).

### 16.4 밝기 보정 (mode 1·4 공통, 2026-12-02)
- 실물에서 자동 노출·인쇄물 반사로 검은 테두리가 회색으로 찍히면 절대 밝기 기준(`max_border_gray` 100, `min_contrast` 35)에 걸렸다.
- 밝기: 테두리 띠 ≤ max(`max_border_gray`, 바깥 띠 × `border_ratio_max`). 대비: (바깥 − 테두리) ≥ min(`min_contrast`, 바깥 × `min_contrast_ratio`).
- `clahe = true`면 국소 대비 보정(CLAHE)한 화면에서도 후보를 찾는다(검사 밝기는 원본 기준).
- 못 찾은 이유(가장 큰 후보가 걸린 검사)를 연결 프로그램 상태 줄과 `[사진 후보]` 로그에 남긴다 — 실물 조정용.

### 16.5 비행 고도에서 바로 촬영 (2026-12-05, 사용자 결정 — 14.3·16.3의 하강·정렬을 대신함)
- 12-05 실물: 정렬이 사진 중심을 사이에 두고 ±10cm로 33초 진동(카메라 위치 지연)하다 `INSPECT_TIMEOUT` → **하강해서 찍는 기능은 포기**.
- `[inspect] align_before_capture = false`(기본, true면 예전 14.3 하강·회전·정밀 정렬)이면 mode 1·4 모두:
  1. 멈춤(mode 1: 사진 발견 즉시 / mode 4: 사진 자리로 `move_to` 뒤) → 회전·하강 없음.
  2. **다가가기:** 관측(14.2 테두리, mode 4는 16.3처럼 테두리 또는 태그 기준) 쪽으로 rc로 가다가 사진 중심이 `nudge_tol_cm`(6) 안에 **한 번** 들어오면 멈춘다(머무를 필요 없음). `nudge_timeout_s`(8) 안에 못 들어와도 다음으로 간다.
  3. **촬영 요청**(14.3/16.3과 같은 `photo_capture`). 연결 프로그램은 테두리가 다 보이는 인식이 `capture_stable_window_s`(2초) 안에
     `capture_stable_count`(3)번, 드론 기준 위치가 서로 `capture_stable_cm`(4) 안이면 **'확실히 인식'**으로 보고 그 장을 잘라 보낸다(`capture_wait_s` 6초까지 기다림).
     mode 4는 마감까지 확실하지 않으면 태그 기준으로 자른다(`[tag_photo] tag_fallback_after_frac` 1.0 = 마감에만).
  4. 서버 `capture_timeout_s`(8) 안에 받으면 `INSPECT_DONE` → LLM(14.5). 고도는 그대로(올라가기 없음), 제자리 호버링.
- 50cm에서는 사진 안쪽이 화면에서 약 55px라 30cm 촬영보다 흐리다(LLM 판별 품질에 영향 가능).

## 17. 차 따라가기 시연 시퀀스 (v0.12, 2026-12-05)
버튼 하나로 정해진 순서를 끝까지 진행한다. 설정 `[demo]`. 차 기능(13장)·드론 따라가기(13.5)를 그대로 쓴다.
```
앱 차 패널 '시연 시작' → cmd demo_start
 1. 드론: (착지면) 이륙 + 초기 정렬 → drone_hover_cm(대로 위, 기본 (138.2, 96.2))로 이동 → 호버링 hover_settle_s
 2. 차: car_start_cm(정문 뒤 50cm, (178.2, 26.9))에 car_start_yaw_deg(330°)로 놓여 있다고 보고 기준점을 잡음
        → car_route_cm 경로 출발 (1.5m 직진 → 왼쪽 90° → 60cm, car_speed_mm_s)
 3. 드론 카메라에 차 태그가 보이고, 차가 드론 밑을 지나 드론 기준 앞쪽 follow_when_ahead_cm(6) 이상 나오면 자동으로 따라가기 (mode following)
 4. 차 경로가 끝나고(CAR_ROUTE_DONE) end_hold_s 더 따라간 뒤 멈추고 호버링 → DEMO_DONE
```
- 명령 `{"type":"cmd","id":"c-1","cmd":"demo_start"}`. 거부: 차 기능 없음 `BAD_REQUEST`, 차 연결 안 됨 `CAR_NOT_CONNECTED`, 드론 연결 안 됨 `NOT_CONNECTED`,
  착지(`idle`)·호버링(`hovering`)이 아니면 `BUSY`, 대기 자리가 지도·반경 밖이면 `check_target` 오류, 배터리 부족 `LOW_BATTERY`.
- 차는 시연 전에 사람이 출발점에 대로 방향으로 놓는다(서버는 그 자리라고 믿고 시작한다).
- event: `DEMO_START`(info) · `DEMO_CAR_STARTED`(info, 차 출발) · `DEMO_FOLLOW`(info, 차 발견 → 따라가기) · `DEMO_DONE`(info) ·
  `DEMO_FAILED`(warn, 차 출발 뒤 `detect_timeout_s` 안에 드론이 차를 못 봄). 그 사이 기존 `ALIGN_*`·`FOLLOW_START`·`CAR_ROUTE_DONE`·`UGV_LOST`도 나온다.
- 미션이라 stop·land·emergency·goto·return_home·앱 끊김 자동 착륙이 먼저다. **시연이 끝나기 전에 멈추면(실패·정지·착륙·차 놓침) 차에도 STOP을 보낸다.**
- 차가 드론 뒤에서 다가오며 보이면 따라가지 않고 제자리에서 기다린다(2026-12-05 실물: 바로 따라가니 드론이 차 뒤로 가려고 뒤로 날아가 차와 엇갈렸고 차가 화면 앞으로 빠져나가 `UGV_LOST`). 앞쪽 `follow_when_ahead_cm` 이상에서 시작하면 드론은 앞으로만 쫓아간다. 메시지는 바뀌지 않음.

## 변경 기록
| 버전 | 날짜 | 내용 |
|---|---|---|
| 0.1 | 2026-11-11 | 최초 초안 |
| 0.2 | 2026-11-11 | `geo`를 네 모서리(sw/se/nw/ne)+`rotation_deg`로 변경, 쌍선형 보간 필수. 지도 x/y가 실제 동/북이 아님을 명시 (지도 30° 회전 발견) |
| 0.3 | 2026-11-11 | 구현에 맞춰 명시: `backend`에 `mock`, event 코드 목록, 성공 ack 형식, `cmd`도 생존 신호, goto 교체·이륙 중 BUSY, 제어 권한 없는 앱은 BUSY (메시지 형식 변화 없음) |
| 0.4 | 2026-11-11 | 7장 추가: 카메라 위치 추정 입력 `POST /vision/pose` (m 단위, 지도 왼쪽 아래 원점). `pos_source`에 `vision` 추가 |
| 0.5 | 2026-11-11 | 구현에 맞춰 명시: 실패 응답 `message`, vision 꺼짐·confidence 범위 → `BAD_REQUEST`, `ts`는 순서 확인용(오래되면 무시), stale 판정은 서버 수신 시각, vision `yaw_deg`는 표시용, 권장 빈도 2Hz 이상, `/` 상태의 `vision.last_age_s`, event `BAD_REQUEST`, 이륙 중 `return_home` BUSY, 귀환 중 goto 교체, `z_cm` 생략 시 고도 클램프, 도착 오차 약 20cm, `api_version` = 명세 버전 |
| 0.6 | 2026-11-11 | 명령권 넘겨받기: 명령권 앱이 끊기면 남은 앱 중 가장 최근 연결 앱이 이어받음. 자동 착륙은 남은 앱이 없을 때(또는 명령권 앱의 ping이 끊길 때) |
| 0.7 | 2026-11-21 | (2026-11-25 추가, 메시지 형식 변화 없음: 초기 정렬 event `ALIGN_START`·`ALIGN_DONE`·`ALIGN_FAILED`·`ALIGN_SKIPPED`, 정렬 중 `taking_off`. real은 이동 전 목표 쪽으로 기수를 돌림 — 서버 내부 동작) 2단계 병합: `/vision/pose`에 `z_m`(표시용) 추가, 조원 yaw 기준 변환 명시. 사건 보고 `POST /vision/incident`(9장), 앱 메시지 `incident`·`incidents`(3.5·3.6), event `INCIDENT_NEW`, 사건 사진 `GET /incidents/{id}/photo.jpg`. 실시간 영상: 입력 `ws /vision/video`(8장), 앱 `ws /ws/video`(10.2). AI 판별은 꺼 둠(`detection: null`). 위치 추적 모드 `esp32`(XIAO 컬러)/`tt_down`(TT 하단 흑백 320×240) 전환: `cmd set_vision_mode`, `state.vision`, `config.vision_modes`, 서버↔연결 프로그램 `vision_mode`/`bridge_status`, `WRONG_MODE`(11장). 사건 보고 기본 = 슬롯 촬영(`config.photo_slots`, 9장). 시험용 합성 카메라와 `GET /sim/truth`(12장). 구현 후 보완: 모듈별 yaw 기준, 슬롯 촬영은 측정 자세만, 서버 사건 검사·위경도 채움·모드별 중복 판정, 영상 앱 5초 정지 시 끊음, 사진 404 `NOT_FOUND`, 비상정지 후 바닥에서도 모드 전환, 카메라 명령 실패는 `CMD_FAILED`, 앱 사건 키 `id@ts` |
| 0.8 | 2026-11-25 | 차(UGV, 미니 경찰차) 제어(13장): 서버가 조원 PWA와 같은 BLE 명령으로 차에 연결(`[car]`, `--car ble/mock/off`). `config.car`, `state.car`, 명령 `car_route`·`car_stop`·`car_estop`·`car_clear_estop`, 조이스틱 `car_drive`(응답 없음), 차 위치 = 드론 인식(`POST /vision/ugv`) + 엔코더, 오류 `CAR_*`, 이벤트 `CAR_*`, `/sim/truth`에 `ugv`. (추가) 드론 차 따라가기(13.5): `cmd follow_start`, `mode` `following`, 입력 `POST /vision/ugv_rel`, 오류 `NOT_FLYING`·`UGV_NOT_SEEN`, 이벤트 `FOLLOW_START`·`UGV_LOST`·`FOLLOW_EDGE`. (추가 2026-11-30) 위치 튐 거르기 `/vision/pose` 응답 `ignored: JUMP`(7.3), 차 출발 지점 기준점 `CAR_START_POSITION`·`CAR_START_SKIPPED`(13장) |
| 0.9 | 2026-11-30 | 검은 테두리 사진 확인 + LLM 판별(14장): 슬롯 촬영 대신 `[incident] method = "border"`(`config.photo_slots` = `[]`). 입력 `POST /vision/photo_rel`, 서버 → vision `photo_capture`, 사건 `method` `border`·`capture_id`·`detection_status`·`detection_error`, 앱 메시지 `incident_update`, `mode` `inspecting`, event `PHOTO_FOUND`·`PHOTO_LOST`·`INSPECT_TIMEOUT`·`PHOTO_CAPTURE_FAILED`·`INSPECT_DONE`·`DETECT_DONE`·`DETECT_FAILED`. AI 판별 켬(조원 OpenAI 코드) |
| 0.10 | 2026-11-30 | 사건 경보 모드 3가지를 앱 설정에서 선택(15장): `border`(mode 1, LLM) / `slot`(mode 2) / `tag`(mode 3, 지도 태그 `alert_tag_ids` 인식 시 멈춤·경보). `cmd set_incident_mode`, `state.incident_mode`, `config.incident_modes`·`alert_tags`, `config.photo_slots` 항상 전체, 서버 → vision `incident_mode`, 사건 `method` `tag`·`tag_id`, event `TAG_ALERT`. LLM은 mode 1만 |
| 0.11 | 2026-12-02 | mode 4 `tag_photo`(16장): 태그(기본 6번) 옆 고정 사진 — `cmd photo_check`, `config.tag_photo`, `incident_modes`에 추가, `photo_capture.expected`, 사건 `method` `tag_photo`·`crop_source`, event `PHOTO_CHECK_START`·`PHOTO_CHECK_TAG_ONLY`. 테두리 감지 밝기 보정(16.4, 상대 밝기·대비, CLAHE, 못 찾은 이유 로그) |
| 0.11 (추가) | 2026-12-05 | 메시지 형식 변화 없음: 하강·정밀 정렬 대신 비행 고도에서 다가가기 → '확실히 인식'(3번 같은 자리)한 장을 보냄(16.5, `[inspect] align_before_capture = false`) |
| 0.12 | 2026-12-05 | 차 따라가기 시연 시퀀스(17장): `cmd demo_start`, event `DEMO_START`·`DEMO_CAR_STARTED`·`DEMO_FOLLOW`·`DEMO_DONE`·`DEMO_FAILED`, 설정 `[demo]` |
