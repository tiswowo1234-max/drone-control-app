"""config/settings.toml 읽기.

코드에 숫자를 직접 쓰지 않기 위해, 조정 가능한 값은 모두 여기서 settings.toml을 읽어 온다.
settings.toml에 없는 서버 내부용 값만 아래 기본값(DEFAULTS)을 쓴다.
"""
from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS_PATH = REPO_ROOT / "config" / "settings.toml"

# 위치 추적 카메라 모드 (docs/api.md 11장): esp32 = XIAO ESP32 컬러, tt_down = TT 하단 카메라(흑백 320x240)
VISION_MODES = ("esp32", "tt_down")
# border = 검은 테두리 사진 확인(2026-11-30 기본, api.md 14장) / slot = S1~S4 슬롯 촬영(꺼 둠) / photo_finder = 조원 사진 찾기
INCIDENT_METHODS = ("border", "slot", "tag", "tag_photo", "photo_finder")
# 앱 설정에서 고르는 사건 경보 모드 (v0.10, api.md 15장): mode 1 border / mode 2 slot / mode 3 tag
INCIDENT_MODES = ("border", "slot", "tag", "tag_photo")   # v0.11: mode 4 tag_photo (api.md 16장)
DETECT_BACKENDS = ("openai", "fake")


@dataclass(frozen=True)
class NoFlyZone:
    name: str
    polygon_cm: list[tuple[float, float]]


@dataclass(frozen=True)
class Limits:
    max_radius_cm: float
    min_alt_cm: float
    max_alt_cm: float
    default_alt_cm: float
    min_battery_pct: float
    link_timeout_s: float
    fixed_alt: bool = False   # true = z_cm 없는 goto·귀환은 항상 default_alt_cm (v0.7, 시연 전 고도 고정)


@dataclass(frozen=True)
class ServerCfg:
    host: str = "0.0.0.0"
    port: int = 8000
    state_hz: float = 5.0


@dataclass(frozen=True)
class VisionCfg:
    """카메라 위치 추정 입력 (docs/api.md 7장, POST /vision/pose)."""
    stale_s: float = 1.0          # 마지막 값을 받은 뒤 이 시간이 지나면 명령 누적 추정으로 넘어간다
    min_confidence: float = 0.0   # 이보다 낮은 confidence는 버린다 (LOW_CONFIDENCE)
    margin_m: float = 0.1         # 지도 경계 밖 이만큼까지는 받아 준다 (추정 오차 여유)
    # 위치 튐 거르기 (2026-11-30 실물: 귀환 중 카메라 위치가 1m 넘게 튀어 드론이 엉뚱하게 계속 감)
    jump_filter: bool = True
    jump_tol_cm: float = 30.0       # 지금 있어야 할 위치(마지막 카메라 위치 + 보낸 이동)에서 이만큼은 허용
    jump_drift_cm_s: float = 10.0   # + 마지막 카메라 위치 뒤 지난 시간 x 이 값 (추정이 어긋나는 만큼)
    jump_max_cm: float = 80.0       # 허용 거리 상한
    jump_confirm: int = 3           # 튄 위치가 연속 이만큼, 서로 jump_confirm_cm 안이면 진짜로 보고 받아들임
    jump_confirm_cm: float = 20.0
    jump_confirm_gap_s: float = 1.0  # 연속으로 볼 최대 간격


@dataclass(frozen=True)
class VideoCfg:
    """실시간 영상 (docs/api.md 8·10.2장). send_* 값은 vision/ 연결 프로그램용이라 서버는 쓰지 않는다."""
    max_frame_kb: float = 300.0   # 이보다 큰 장은 버린다
    max_fps: float = 10.0         # 앱 하나에 보내는 초당 최대 장수
    stale_s: float = 2.0          # 이 시간 동안 새 장이 없으면 "영상 끊김"


@dataclass(frozen=True)
class IncidentCfg:
    """사건 보고 (docs/api.md 9장). 서버가 쓰는 값만."""
    same_place_m: float = 0.15    # 슬롯이 없을 때 이 거리 안이면 같은 사건
    dedup_s: float = 30.0         # 같은 슬롯/장소가 이 시간 안에 다시 오면 중복
    keep: int = 20                # 메모리에 두는 최근 사건 수
    max_photo_kb: float = 500.0   # 사진 한 장 최대 크기 (디코딩 후)
    method: str = "border"        # 서버를 켰을 때의 사건 경보 모드 (앱에서 바꿈, v0.10 15장)
    alert_tag_ids: tuple[int, ...] = (0, 4, 16, 19)   # mode 3 경보 태그 (지도 태그 번호)
    # LLM 판별 (2026-11-30 켬, api.md 14.5). 조원 LLM_detects(OpenAI) 기본값
    detect: bool = False
    detect_backend: str = "openai"
    llm_model: str = "gpt-6-luna"
    llm_reasoning_effort: str = "low"
    llm_image_detail: str = "auto"
    llm_language: str = "Korean"
    llm_risk_bias: bool = False   # (2026-12-05) true = 조금이라도 위험 가능성이 있으면 위험으로 답하게 하는 프롬프트 (시연용)
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 2
    llm_max_output_tokens: int = 4000
    llm_stop_at_usd: float = 3.0


@dataclass(frozen=True)
class InspectCfg:
    """검은 테두리 사진 확인 (2026-11-30~, api.md 14장). 서버가 쓰는 값 (vision 값은 vision/bridge/config.py)."""
    enabled: bool = False
    photo_short_cm: float = 13.0
    photo_long_cm: float = 19.0
    border_cm: float = 2.0
    trigger_min_obs: int = 3
    trigger_window_s: float = 1.0
    revisit_cm: float = 30.0
    revisit_s: float = 180.0
    period_s: float = 0.1
    gain_per_s: float = 0.8
    max_speed_cm_s: float = 10.0
    center_tol_cm: float = 2.5
    hold_radius_cm: float = 1.5      # 이 안이면 수평 속도 0 (rc 최소값 때문에 목표 근처에서 왔다 갔다 하지 않게)
    # (2026-12-05 사용자 결정) false = 하강·회전·정밀 정렬 없이 비행 고도에서: 사진 쪽으로 가볍게 다가가(nudge) 바로 촬영 요청
    align_before_capture: bool = True
    nudge_tol_cm: float = 6.0        # 다가가기: 사진 중심이 이 안에 한 번 들어오면 멈춤 (머무를 필요 없음)
    nudge_timeout_s: float = 8.0     # 다가가기 최대 시간. 지나도 촬영은 요청한다
    descend_radius_cm: float = 8.0   # 사진 중심이 이 안이면 회전·하강 시작 (예전엔 center_tol_cm x 2 = 5cm)
    yaw_tol_deg: float = 6.0
    rotate_settle_s: float = 0.5
    vz_gain_per_s: float = 0.8
    max_vz_cm_s: float = 10.0
    alt_tol_cm: float = 4.0
    fill_frac: float = 0.8
    min_alt_cm: float = 30.0
    settle_s: float = 1.0
    lost_s: float = 0.5
    coast_s: float = 2.0
    coast_scale: float = 0.5
    align_timeout_s: float = 40.0
    capture_timeout_s: float = 5.0

    @property
    def outer_cm(self) -> tuple[float, float]:
        """바깥 테두리 (짧은 변, 긴 변) cm."""
        return self.photo_short_cm + 2 * self.border_cm, self.photo_long_cm + 2 * self.border_cm


@dataclass(frozen=True)
class DemoCfg:
    """차 따라가기 시연 시퀀스 (2026-12-05, api.md 17장)."""
    car_start_cm: tuple[float, float] = (178.2, 26.9)
    car_start_yaw_deg: float = 330.0
    car_route_cm: tuple[tuple[float, float], ...] = ((103.2, 156.8), (51.2, 126.8))
    car_speed_mm_s: float = 60.0
    drone_hover_cm: tuple[float, float] = (138.2, 96.2)
    hover_settle_s: float = 2.0
    detect_timeout_s: float = 60.0
    end_hold_s: float = 3.0
    follow_when_ahead_cm: float = 6.0


@dataclass(frozen=True)
class TagPhotoCfg:
    """mode 4: 태그 옆 고정 사진 (2026-12-02~, api.md 16장)."""
    anchor_tag_id: int = 6
    gap_cm: float = 0.0
    border_max_offset_cm: float = 8.0
    tag_fix_max_age_s: float = 0.6


@dataclass(frozen=True)
class BridgeCfg:
    """vision/ 연결 프로그램 (docs/api.md 11장). 서버는 default_mode와 (사진 확인 촬영 높이 계산용) 카메라 값만 쓴다."""
    default_mode: str = "tt_down"
    tt_width_px: int = 320
    tt_height_px: int = 240
    tt_hfov_deg: float = 75.5
    tt_mount_yaw_deg: float = -90.0
    esp32_width_px: int = 320
    esp32_height_px: int = 240
    esp32_hfov_deg: float = 68.0
    esp32_mount_yaw_deg: float = 0.0

    def camera(self, mode: str) -> tuple[int, int, float, float]:
        """(가로 px, 세로 px, 가로 시야각 °, 장착 yaw °) — 위치 추적 모드별."""
        if mode == "esp32":
            return self.esp32_width_px, self.esp32_height_px, self.esp32_hfov_deg, self.esp32_mount_yaw_deg
        return self.tt_width_px, self.tt_height_px, self.tt_hfov_deg, self.tt_mount_yaw_deg


@dataclass(frozen=True)
class CarCfg:
    """[car] UGV(미니 경찰차) BLE 제어. mode = ble | mock | off."""
    mode: str = "off"
    ble_name: str = "PoliceCar-XIAO"
    ble_address: str = ""
    service_uuid: str = "8f9a0001-6c2e-4c1a-9d21-55a0a1110000"
    rx_uuid: str = "8f9a0002-6c2e-4c1a-9d21-55a0a1110000"
    tx_uuid: str = "8f9a0003-6c2e-4c1a-9d21-55a0a1110000"
    chunk_bytes: int = 18
    max_speed_mm_s: float = 100.0
    max_omega_rad_s: float = 1.5
    route_speed_mm_s: float = 60.0
    max_points: int = 16
    drive_timeout_s: float = 0.5
    pose_fresh_s: float = 1.0
    route_anchor_max_s: float = 120.0
    map_margin_cm: float = 5.0
    odom_jump_mm: float = 300.0
    reset_wait_s: float = 1.5
    route_start_timeout_s: float = 2.0
    mock_start_cm: tuple[float, float] = (120.0, 70.0)
    mock_start_yaw_deg: float = 0.0
    # 드론 없이 경로 주행 (2026-11-30): 차를 출발 위치(정문)에 놓고 켜면, 서버가 처음 연결될 때 그 자리를 차 위치로 잡는다
    start_auto: bool = False
    start_cm: tuple[float, float] = (153.2, 70.2)
    start_yaw_deg: float = 330.0      # 차 앞쪽이 보는 지도 방향 (위쪽 0·시계 +)
    start_odom_tol_mm: float = 50.0   # 첫 STATUS의 엔코더 위치가 원점에서 이 안이어야 '켜진 그 자리'로 본다
    start_anchor_max_s: float = 0.0   # 정문 기준점으로 경로를 보낼 수 있는 시간 (0 = 제한 없음)
    # 블루투스를 서버와 같은 프로세스에서 쓸지: auto(Mac만 따로) | same | separate
    # Mac은 블루투스 권한이 없으면 그 프로세스를 강제 종료하므로, 서버(드론 제어)와 분리한다 (2026-11-29)
    ble_process: str = "auto"


@dataclass(frozen=True)
class PhotoSlot:
    """사건 사진 슬롯 S1~S4 ([[photo_slots]], 지도 cm)."""
    slot: int
    name: str
    center_cm: tuple[float, float]
    corners_cm: list[tuple[float, float]]

    def to_json(self) -> dict:
        return {"slot": self.slot, "name": self.name,
                "center_cm": {"x_cm": self.center_cm[0], "y_cm": self.center_cm[1]},
                "corners_cm": [list(p) for p in self.corners_cm]}


@dataclass(frozen=True)
class MockCfg:
    speed_cm_s: float = 50.0          # 수평 이동 속도
    vertical_speed_cm_s: float = 40.0  # 이착륙·고도 변경 속도
    takeoff_height_cm: float = 100.0   # TT는 이륙하면 약 1m에서 멈춘다
    battery_start_pct: float = 100.0
    battery_drain_flying_pct_per_min: float = 6.0
    battery_drain_idle_pct_per_min: float = 0.5
    time_scale: float = 1.0            # 테스트에서 빠르게 돌릴 때 > 1
    yaw_speed_deg_s: float = 90.0      # rotate_by 회전 속도 (사진 확인 정렬)
    pos_source: str = "estimate"      # estimate = 가짜 드론 자체 위치 / vision = POST /vision/pose 값


@dataclass(frozen=True)
class TelloCfg:
    """sim/real 공통 (djitellopy 기반) 비행 설정."""
    speed_cm_s: int = 50          # go_xyz_speed 속도 (10..100)
    segment_cm: float = 50.0      # 한 번에 보내는 최대 이동 거리 (짧을수록 stop이 빨리 먹힘)
    arrive_tol_cm: float = 20.0   # TT go 명령 최소 이동량이 20cm라 그보다 가까우면 도착으로 본다
    pos_source: str = "estimate"  # sim: estimate | sim_truth | vision / real: estimate | mission_pad | vision
    go_axes: str = "sdk"          # sdk: go(x=전진, y=왼쪽) / sim: go(a=오른쪽, b=전진) — 시뮬레이터 차이
    host: str = "127.0.0.1"       # sim 전용
    port: int = 9911              # sim 전용
    simulator_python_dir: str = "RoboMasterTT-Simulator beta/Python"  # sim 전용 (가짜 djitellopy 위치)
    auto_reset_after_emergency: bool = True  # sim 전용
    max_height_cm: float = 0.0  # 기체 높이 상한(기체 cm). 0이면 없음. 시뮬레이터는 높이 센서가 약 29.8 m에서 멈춘다
    land_descend_to_cm: float = 0.0  # 착륙 전에 이 높이(기체 cm)까지 go로 먼저 내려온다. 0이면 바로 land
    keepalive_s: float = 0.0    # real: 비행 중 이 시간 동안 명령이 없으면 'rc 0 0 0 0'을 보낸다(TT는 15초 무명령이면 스스로 착륙). 0이면 끔
    ground_h_cm: float = 0.0    # real: 비행 중인데 TT 높이(h)가 이 값 이하로 ground_s초 이어지면 '스스로 착륙'으로 본다. 0이면 끔
    ground_s: float = 1.0
    alt_source: str = "h"       # real: 고도 = "h"(TT 이륙 기준 추정) / "tof"(거리 센서, 하한·범위 밖이면 h)
    tof_min_cm: float = 15.0     # 이보다 작은 tof는 믿지 않음(센서 하한 약 10cm)
    tof_max_cm: float = 400.0
    heading_from_vision: bool = False   # real: 카메라로 잰 방향으로 TT 방향 센서를 보정해 이동 방향을 계산
    heading_min_samples: int = 5        # 이만큼 모이면 보정 시작
    heading_samples: int = 20           # 최근 표본 수 (원형 평균)
    heading_max_spread_deg: float = 10.0  # 표본 흔들림(원형 표준편차)이 이보다 크면 보정값을 바꾸지 않음
    heading_min_confidence: float = 0.6   # 이보다 신뢰도 낮은 카메라 값(추적 예측값 등)은 표본에서 뺌
    # 출동 방향 바라보기 (2026-11-25): 이동 전에 목표 쪽으로 기수를 돌린 뒤 주로 '전진'으로 이동한다.
    # 실제 드론(항등 좌표)에서만 동작한다 — 시뮬레이터는 좌우 반전 좌표라 쓰지 않는다.
    face_target: bool = False
    face_min_dist_cm: float = 30.0      # 남은 수평 거리가 이보다 짧으면 돌지 않는다
    face_min_deg: float = 10.0          # 목표 방향과 기수 차이가 이보다 작으면 돌지 않는다
    face_settle_s: float = 0.5          # 회전 뒤 센서·카메라가 안정될 때까지 기다리는 시간
    # 속도 명령 rc (UGV 따라가기, 2026-11-25): rc 값(-100~100) = cm/s x rc_per_cm_s. 실물에서 맞춰야 한다
    rc_per_cm_s: float = 1.0
    # (2026-12-02 실물) rc 값이 이보다 작으면(0은 제외) 방향은 그대로 두고 이 크기까지 올린다 — TT는 rc 3~7에 거의 안 움직였음.
    # 수평(앞·오른쪽)은 둘 중 큰 쪽이 rc_min이 되게 함께 키우고, 상하는 따로. 0이면 끔(sim·mock 기본)
    rc_min: float = 0.0
    # (2026-12-05 실물) 이륙 대답이 빠지면 높이(tof 또는 h)가 이 이상이면 이륙한 것으로 보고 계속한다
    takeoff_verify_cm: float = 30.0
    # real 전용: djitellopy 명령 응답 기다리는 시간·시도 횟수 (기본값 = djitellopy 기본 7초·3번).
    # 3번이면 7초 넘게 걸린 이동·회전을 다시 보내 두 번 실행된다(2026-11-29 실물: go 두 번, cw 163 → 326°).
    cmd_timeout_s: float = 7.0
    cmd_retries: int = 3
    # 명령 대답이 이 시간 넘게 안 오면 기다리는 중에도 유지 신호를 보냄 (TT 15초 자동 착륙 방지). 0 = 끔
    stuck_keepalive_s: float = 0.0


@dataclass(frozen=True)
class AlignCfg:
    """초기 정렬 (2026-11-25): 연결 후 첫 이륙 때 가장 가까운 AprilTag 위로 가서 위치·방향을 확정한다."""
    enabled: bool = False
    tags_file: str = ""           # 비우면 vision 연결 프로그램과 같은 태그 지도(조원 원본, [bridge] extra_tags면 확장판)
    max_tag_dist_cm: float = 80.0  # 가장 가까운 태그가 이보다 멀면 정렬하지 않는다
    wait_fix_s: float = 3.0       # 이륙 후 첫 카메라 위치를 기다리는 시간 (없으면 추정 위치로 태그를 고른다)
    min_fixes: int = 5            # 태그 위에서 이만큼 카메라 위치를 받아야 정렬 완료
    min_confidence: float = 0.6   # 이보다 신뢰도가 낮은 카메라 위치(추적 예측값 등)는 세지 않는다
    require_heading: bool = True  # real: 방향 보정값(heading_from_vision)이 정해져야 완료
    timeout_s: float = 10.0       # 태그 위에서 이 시간 안에 완료하지 못하면 실패로 알리고 계속한다


@dataclass(frozen=True)
class FollowCfg:
    """UGV 따라가기 (2026-11-25~): 드론 하단 카메라가 본 차 태그의 '드론 기준 상대 위치'로 rc 속도를 정한다."""
    enabled: bool = True
    distance_cm: float = 6.0       # 차 뒤 이 거리에 뜬다 ([ugv] follow_distance_cm에서 읽음)
    period_s: float = 0.1          # 속도 명령 간격
    gain_per_s: float = 0.8        # 속도(cm/s) = 거리 오차(cm) x 이 값
    max_speed_cm_s: float = 15.0   # 수평 속도 상한
    deadband_cm: float = 3.0       # 오차가 이보다 작으면 그 축은 0 (작은 흔들림 무시)
    start_max_age_s: float = 1.0   # 시작할 때 차를 이 시간 안에 봤어야 한다
    lost_s: float = 0.5            # 이 시간 못 보면 '놓침' → 마지막 속도 x coast_scale로 천천히
    coast_s: float = 2.0           # 이 시간까지 못 찾으면 호버링하고 따라가기를 끝낸다 (UGV_LOST)
    coast_scale: float = 0.5
    edge_lookahead_s: float = 0.5  # 지금 속도로 이 시간 뒤 위치가 지도 경계·반경 밖이면 속도 0


@dataclass(frozen=True)
class SimCalibration:
    """시뮬레이터 좌표(m) ↔ 지도 좌표(cm).

    1) 시뮬레이터 평면 (x, z)에서 origin을 빼고, map_x_from/map_y_from 축을 골라 (a, b)를 만든다.
       (거울 반전이 있으면 축 부호로 표현: 예) a = -x)
    2) (a, b)를 rotation_deg만큼 돌리고 scale_cm_per_m을 곱하면 지도 cm.
         map_x = scale * ( a*cos + b*sin ),  map_y = scale * ( -a*sin + b*cos )
    높이도 같은 배율을 쓴다: 지도 z(cm) = 시뮬레이터 높이(m) * scale_cm_per_m
    """
    origin_x_m: float = 0.0
    origin_z_m: float = 0.0
    scale_cm_per_m: float = 100.0
    map_x_from: str = "+x"
    map_y_from: str = "+z"
    rotation_deg: float = 0.0

    @staticmethod
    def _axis(spec: str) -> tuple[float, float]:
        sign = 1.0 if spec[0] == "+" else -1.0
        return (sign, 0.0) if spec[1] == "x" else (0.0, sign)

    def matrix(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """시뮬레이터 (dx, dz) m → 지도 (dx, dy) cm 선형 변환 2x2."""
        ax, bx = self._axis(self.map_x_from), self._axis(self.map_y_from)
        c, s = math.cos(math.radians(self.rotation_deg)), math.sin(math.radians(self.rotation_deg))
        k = self.scale_cm_per_m
        r0 = (k * (c * ax[0] + s * bx[0]), k * (c * ax[1] + s * bx[1]))
        r1 = (k * (-s * ax[0] + c * bx[0]), k * (-s * ax[1] + c * bx[1]))
        return r0, r1

    def sim_delta_to_map(self, dx_m: float, dz_m: float) -> tuple[float, float]:
        r0, r1 = self.matrix()
        return r0[0] * dx_m + r0[1] * dz_m, r1[0] * dx_m + r1[1] * dz_m

    def map_delta_to_sim(self, dx_cm: float, dy_cm: float) -> tuple[float, float]:
        (a, b), (c, d) = self.matrix()
        det = a * d - b * c
        return (d * dx_cm - b * dy_cm) / det, (-c * dx_cm + a * dy_cm) / det

    def sim_to_map(self, sx: float, sz: float) -> tuple[float, float]:
        """시뮬레이터 평면 좌표(m) → 지도 cm."""
        return self.sim_delta_to_map(sx - self.origin_x_m, sz - self.origin_z_m)

    def map_to_sim(self, x_cm: float, y_cm: float) -> tuple[float, float]:
        dx, dz = self.map_delta_to_sim(x_cm, y_cm)
        return dx + self.origin_x_m, dz + self.origin_z_m

    def sim_yaw_to_map(self, yaw_deg: float) -> float:
        """시뮬레이터 yaw(+z가 0, 시계방향 +) → 지도 yaw(지도 위쪽 0, 시계방향 +)."""
        r = math.radians(yaw_deg)
        mx, my = self.sim_delta_to_map(math.sin(r), math.cos(r))
        return math.degrees(math.atan2(mx, my))


@dataclass(frozen=True)
class Settings:
    map_width_cm: float
    map_height_cm: float
    home_x_cm: float
    home_y_cm: float
    limits: Limits
    no_fly_zones: list[NoFlyZone]
    geo: dict[str, Any] | None
    backend: str
    server: ServerCfg = field(default_factory=ServerCfg)
    mock: MockCfg = field(default_factory=MockCfg)
    sim: TelloCfg = field(default_factory=TelloCfg)
    real: TelloCfg = field(default_factory=TelloCfg)
    sim_calibration: SimCalibration = field(default_factory=SimCalibration)
    vision: VisionCfg = field(default_factory=VisionCfg)
    video: VideoCfg = field(default_factory=VideoCfg)
    incident: IncidentCfg = field(default_factory=IncidentCfg)
    bridge: BridgeCfg = field(default_factory=BridgeCfg)
    align: AlignCfg = field(default_factory=AlignCfg)
    photo_slots: list[PhotoSlot] = field(default_factory=list)
    car: CarCfg = field(default_factory=CarCfg)
    follow: FollowCfg = field(default_factory=FollowCfg)
    inspect: InspectCfg = field(default_factory=InspectCfg)
    tag_photo: TagPhotoCfg = field(default_factory=TagPhotoCfg)
    demo: DemoCfg = field(default_factory=DemoCfg)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


def _sub(cls, table: dict[str, Any] | None, base=None):
    """dataclass 기본값 위에 toml 테이블 값을 덮어쓴다 (모르는 키는 무시)."""
    base = base or cls()
    if not table:
        return base
    names = cls.__dataclass_fields__.keys()
    kwargs = {k: getattr(base, k) for k in names}
    kwargs.update({k: v for k, v in table.items() if k in names})
    return cls(**kwargs)


def _geo(table: dict[str, Any] | None) -> dict[str, Any] | None:
    if not table:
        return None
    """[geo] → config.geo. 명세의 sw/ne에 더해, 있으면 se/nw(이미지 기준 네 모서리)와
    rotation_deg도 보낸다 — 지도가 30° 회전돼 있어 쌍선형 보간에 네 모서리가 필요하다."""
    try:
        geo: dict[str, Any] = {}
        for corner in ("sw", "se", "nw", "ne"):
            if f"{corner}_lat" in table and f"{corner}_lon" in table:
                geo[corner] = {"lat": float(table[f"{corner}_lat"]), "lon": float(table[f"{corner}_lon"])}
        if "sw" not in geo or "ne" not in geo:
            return None
        if "rotation_deg" in table:
            geo["rotation_deg"] = float(table["rotation_deg"])
        return geo
    except (TypeError, ValueError):
        return None


def _photo_slots(items: list[dict[str, Any]]) -> list[PhotoSlot]:
    out = []
    for it in items:
        c = it["center_cm"]
        out.append(PhotoSlot(slot=int(it["slot"]), name=str(it.get("name", f"S{it['slot']}")),
                             center_cm=(float(c[0]), float(c[1])),
                             corners_cm=[(float(p[0]), float(p[1])) for p in it.get("corners_cm", [])]))
    return out


def _car(table: dict[str, Any] | None) -> CarCfg:
    c = _sub(CarCfg, table)
    st, s0 = c.mock_start_cm, c.start_cm
    return replace(c, mock_start_cm=(float(st[0]), float(st[1])), start_cm=(float(s0[0]), float(s0[1])))


def _incident(table: dict[str, Any] | None) -> IncidentCfg:
    c = _sub(IncidentCfg, table)
    ids = c.alert_tag_ids
    return replace(c, alert_tag_ids=tuple(ids) if isinstance(ids, (list, tuple)) else ())


def _demo(table: dict[str, Any] | None) -> DemoCfg:
    c = _sub(DemoCfg, table)
    xy = lambda p: (float(p[0]), float(p[1]))
    return replace(c, car_start_cm=xy(c.car_start_cm), drone_hover_cm=xy(c.drone_hover_cm),
                   car_route_cm=tuple(xy(p) for p in c.car_route_cm))


def _follow(raw: dict[str, Any]) -> FollowCfg:
    """[follow] + 따라가기 거리는 vision과 함께 쓰는 [ugv] follow_distance_cm에서 읽는다."""
    table = dict(raw.get("follow") or {})
    ugv = raw.get("ugv") or {}
    if "follow_distance_cm" in ugv and "distance_cm" not in table:
        table["distance_cm"] = float(ugv["follow_distance_cm"])
    return _sub(FollowCfg, table)


def load_settings(path: str | Path | None = None) -> Settings:
    path = Path(path) if path else DEFAULT_SETTINGS_PATH
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    lim = raw["limits"]
    limits = Limits(
        max_radius_cm=float(lim["max_radius_cm"]),
        min_alt_cm=float(lim["min_alt_cm"]),
        max_alt_cm=float(lim["max_alt_cm"]),
        default_alt_cm=float(lim["default_alt_cm"]),
        min_battery_pct=float(lim["min_battery_pct"]),
        link_timeout_s=float(lim["link_timeout_s"]),
        fixed_alt=bool(lim.get("fixed_alt", False)),
    )
    zones = [
        NoFlyZone(name=str(z.get("name", "")), polygon_cm=[(float(p[0]), float(p[1])) for p in z["polygon_cm"]])
        for z in raw.get("no_fly_zones", [])
    ]
    real_defaults = TelloCfg(go_axes="sdk", keepalive_s=5.0, ground_h_cm=10.0, ground_s=1.0, heading_from_vision=True,
                             alt_source="tof", face_target=True)
    sim_defaults = TelloCfg(go_axes="sim")
    s = Settings(
        map_width_cm=float(raw["map"]["width_cm"]),
        map_height_cm=float(raw["map"]["height_cm"]),
        home_x_cm=float(raw["home"]["x_cm"]),
        home_y_cm=float(raw["home"]["y_cm"]),
        limits=limits,
        no_fly_zones=zones,
        geo=_geo(raw.get("geo")),
        backend=str(raw.get("backend", {}).get("mode", "sim")),
        server=_sub(ServerCfg, raw.get("server")),
        mock=_sub(MockCfg, raw.get("mock")),
        sim=_sub(TelloCfg, raw.get("sim"), sim_defaults),
        real=_sub(TelloCfg, raw.get("real"), real_defaults),
        sim_calibration=_sub(SimCalibration, raw.get("sim_calibration")),
        vision=_sub(VisionCfg, raw.get("vision")),
        video=_sub(VideoCfg, raw.get("video")),
        incident=_incident(raw.get("incident")),
        bridge=_sub(BridgeCfg, raw.get("bridge")),
        align=_sub(AlignCfg, raw.get("align")),
        photo_slots=_photo_slots(raw.get("photo_slots", [])),
        car=_car(raw.get("car")),
        follow=_follow(raw),
        inspect=_sub(InspectCfg, raw.get("inspect")),
        tag_photo=_sub(TagPhotoCfg, raw.get("tag_photo")),
        demo=_demo(raw.get("demo")),
        raw=raw,
    )
    validate(s)
    return s


def validate(s: Settings) -> None:
    """설정값끼리 모순이 있으면 서버를 켜기 전에 알려 준다."""
    L = s.limits
    errs = []
    if not (0 <= s.home_x_cm <= s.map_width_cm and 0 <= s.home_y_cm <= s.map_height_cm):
        errs.append("home이 지도 밖에 있습니다")
    if not (L.min_alt_cm <= L.default_alt_cm <= L.max_alt_cm):
        errs.append("default_alt_cm이 min_alt_cm~max_alt_cm 범위 밖입니다")
    for cfg_name in ("sim", "real"):
        c: TelloCfg = getattr(s, cfg_name)
        if c.go_axes not in ("sdk", "sim"):
            errs.append(f"[{cfg_name}] go_axes는 'sdk' 또는 'sim'이어야 합니다")
        if not 10 <= c.speed_cm_s <= 100:
            errs.append(f"[{cfg_name}] speed_cm_s는 10~100이어야 합니다")
        if c.cmd_timeout_s <= 0 or c.cmd_retries < 1:
            errs.append(f"[{cfg_name}] cmd_timeout_s > 0, cmd_retries >= 1 이어야 합니다")
    allowed = {"mock": ("estimate", "vision"), "sim": ("estimate", "sim_truth", "vision"),
               "real": ("estimate", "mission_pad", "vision")}
    for name, ok in allowed.items():
        src = getattr(s, name).pos_source
        if src not in ok:
            errs.append(f"[{name}] pos_source '{src}'는 {' | '.join(ok)} 중 하나여야 합니다")
    if s.vision.stale_s <= 0 or s.vision.margin_m < 0:
        errs.append("[vision] stale_s > 0, margin_m >= 0 이어야 합니다")
    if s.bridge.default_mode not in VISION_MODES:
        errs.append(f"[bridge] default_mode는 {' | '.join(VISION_MODES)} 중 하나여야 합니다")
    if s.video.max_fps <= 0 or s.video.stale_s <= 0 or s.video.max_frame_kb <= 0:
        errs.append("[video] max_fps, stale_s, max_frame_kb는 0보다 커야 합니다")
    if s.incident.keep < 1 or s.incident.max_photo_kb <= 0:
        errs.append("[incident] keep >= 1, max_photo_kb > 0 이어야 합니다")
    if len({p.slot for p in s.photo_slots}) != len(s.photo_slots):
        errs.append("[[photo_slots]] slot 번호가 겹칩니다")
    for spec in (s.sim_calibration.map_x_from, s.sim_calibration.map_y_from):
        if spec not in ("+x", "-x", "+z", "-z"):
            errs.append(f"[sim_calibration] 축 설정 '{spec}'이 잘못됐습니다 (+x -x +z -z)")
    c = s.car
    if c.mode not in ("ble", "mock", "off"):
        errs.append("[car] mode는 ble | mock | off 중 하나여야 합니다")
    if not (0 < c.max_speed_mm_s <= 200 and 0 < c.max_omega_rad_s <= 3 and 0 < c.route_speed_mm_s <= c.max_speed_mm_s):
        errs.append("[car] 속도 값이 이상합니다 (0 < route_speed_mm_s <= max_speed_mm_s <= 200, max_omega_rad_s <= 3)")
    if c.ble_process not in ("auto", "same", "separate"):
        errs.append("[car] ble_process는 auto | same | separate 중 하나여야 합니다")
    if c.max_points < 2 or c.chunk_bytes < 1 or c.drive_timeout_s <= 0:
        errs.append("[car] max_points >= 2, chunk_bytes >= 1, drive_timeout_s > 0 이어야 합니다")
    f = s.follow
    if not (f.period_s > 0 and f.gain_per_s > 0 and 0 < f.max_speed_cm_s <= 100 and f.distance_cm >= 0
            and 0 < f.lost_s <= f.coast_s and 0 <= f.coast_scale <= 1 and f.edge_lookahead_s >= 0):
        errs.append("[follow] 값이 이상합니다 (period_s·gain_per_s > 0, edge_lookahead_s >= 0, 0 < max_speed_cm_s <= 100, "
                    "0 < lost_s <= coast_s, 0 <= coast_scale <= 1)")
    inc = s.incident
    if not inc.alert_tag_ids or not all(isinstance(t, int) and not isinstance(t, bool) and t >= 0 for t in inc.alert_tag_ids):
        errs.append("[incident] alert_tag_ids는 0 이상 정수 목록이어야 합니다")
    if inc.method not in INCIDENT_METHODS:
        errs.append(f"[incident] method는 {' | '.join(INCIDENT_METHODS)} 중 하나여야 합니다")
    if inc.detect_backend not in DETECT_BACKENDS:
        errs.append(f"[incident] detect_backend는 {' | '.join(DETECT_BACKENDS)} 중 하나여야 합니다")
    if inc.llm_timeout_s <= 0 or inc.llm_max_retries < 0 or inc.llm_stop_at_usd < 0:
        errs.append("[incident] llm_timeout_s > 0, llm_max_retries >= 0, llm_stop_at_usd >= 0 이어야 합니다")
    i = s.inspect
    if not (i.photo_short_cm > 0 and i.photo_long_cm >= i.photo_short_cm and i.border_cm > 0):
        errs.append("[inspect] 사진 크기가 이상합니다 (photo_long_cm >= photo_short_cm > 0, border_cm > 0)")
    if i.nudge_tol_cm <= 0 or i.nudge_timeout_s < 0:
        errs.append("[inspect] nudge_tol_cm > 0, nudge_timeout_s >= 0 이어야 합니다")
    if not (0 <= i.hold_radius_cm < i.center_tol_cm <= i.descend_radius_cm):
        errs.append("[inspect] 0 <= hold_radius_cm < center_tol_cm <= descend_radius_cm 이어야 합니다")
    if s.real.rc_min < 0 or s.real.rc_min > 100 or s.sim.rc_min < 0 or s.sim.rc_min > 100:
        errs.append("[real]/[sim] rc_min은 0~100이어야 합니다")
    if not (i.trigger_min_obs >= 1 and i.trigger_window_s > 0 and i.period_s > 0 and i.gain_per_s > 0
            and 0 < i.max_speed_cm_s <= 100 and i.vz_gain_per_s > 0 and 0 < i.max_vz_cm_s <= 100
            and i.center_tol_cm > 0 and i.yaw_tol_deg > 0 and i.alt_tol_cm > 0 and 0 < i.fill_frac <= 1
            and i.settle_s >= 0 and 0 < i.lost_s <= i.coast_s and 0 <= i.coast_scale <= 1
            and i.align_timeout_s > 0 and i.capture_timeout_s > 0):
        errs.append("[inspect] 정렬 값이 이상합니다 (양수여야 하는 값, 0 < fill_frac <= 1, 0 < lost_s <= coast_s, 0 <= coast_scale <= 1)")
    dm = s.demo
    inside = lambda p: 0 <= p[0] <= s.map_width_cm and 0 <= p[1] <= s.map_height_cm
    if not (dm.car_route_cm and all(inside(p) for p in (dm.car_start_cm, dm.drone_hover_cm, *dm.car_route_cm))):
        errs.append("[demo] 출발점·경로점·드론 위치는 지도 안이어야 하고 경로점이 하나 이상 있어야 합니다")
    if dm.hover_settle_s < 0 or dm.detect_timeout_s <= 0 or dm.end_hold_s < 0 or dm.car_speed_mm_s <= 0:
        errs.append("[demo] hover_settle_s >= 0, detect_timeout_s > 0, end_hold_s >= 0, car_speed_mm_s > 0 이어야 합니다")
    tp = s.tag_photo
    if tp.gap_cm < 0 or tp.border_max_offset_cm <= 0 or tp.tag_fix_max_age_s <= 0:
        errs.append("[tag_photo] gap_cm >= 0, border_max_offset_cm > 0, tag_fix_max_age_s > 0 이어야 합니다")
    if i.min_alt_cm > L.max_alt_cm:
        errs.append("[inspect] min_alt_cm이 [limits] max_alt_cm보다 큽니다")
    if errs:
        raise ValueError("settings.toml 오류: " + "; ".join(errs))
