"""config/settings.toml 읽기 — 연결 프로그램이 쓰는 값만 모아 둔다 (숫자를 코드에 직접 쓰지 않는다)."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

VISION_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = VISION_DIR.parent
DEFAULT_SETTINGS = PROJECT_DIR / "config" / "settings.toml"
TEAMMATE_DIR = VISION_DIR / "teammate"
MODES = ("esp32", "tt_down")
# (v0.10) 사건 경보 모드: 서버가 ws /vision/video incident_mode로 바꾼다 (docs/api.md 15장).
# photo_finder(조원 사진 찾기)는 설정 파일로만 고를 수 있는 시험용.
# (v0.11) tag_photo = mode 4: 태그 옆 고정 사진 (docs/api.md 16장)
INCIDENT_MODES = ("border", "slot", "tag", "tag_photo")
PHOTO_MODES = ("border", "tag_photo")   # 검은 테두리를 찾고 photo_rel·photo_capture를 처리하는 모드
INCIDENT_METHODS = INCIDENT_MODES + ("photo_finder",)
DEFAULT_ALERT_TAG_IDS = (0, 4, 16, 19)   # [incident] alert_tag_ids가 없을 때 (2026-11-30 사용자 선택)


@dataclass(frozen=True)
class Slot:
    slot: int
    name: str
    center_m: tuple[float, float]
    corners_m: tuple[tuple[float, float], ...]  # settings.toml 순서 그대로 (조원 slots.json과 같음)
    up_xy: tuple[float, float] | None = None    # 조원 slots.json의 up_xy (사진 위쪽 방향, 지도 기준 단위 벡터)


@dataclass(frozen=True)
class UgvConfig:
    """[ugv] UGV 따라가기 (설정 파일에 섹션이 없으면 꺼진 상태)."""
    enabled: bool = False
    tag_id: int = 100
    tag_size_m: float = 0.08
    height_m: float = 0.15
    tag_yaw_deg: float = 0.0
    follow_distance_m: float = 0.06
    max_tilt_deg: float = 25.0
    log_every_s: float = 1.0
    max_height_err_m: float = 0.08


@dataclass(frozen=True)
class InspectConfig:
    """[inspect] 검은 테두리 사진 확인 (docs/api.md 14장). 설정 파일에 섹션이 없으면 꺼진 상태."""
    enabled: bool = False
    photo_short_cm: float = 13.0      # 안쪽 사진 짧은 변
    photo_long_cm: float = 19.0       # 안쪽 사진 긴 변
    border_cm: float = 2.0            # 검은 테두리 두께 (네 변 같음)
    size_tol: float = 0.25            # 카메라로 계산한 바깥 크기 허용 비율
    max_border_gray: float = 100.0    # 테두리 띠 밝기 중앙값 상한
    min_contrast: float = 35.0        # 바깥 띠 밝기 - 테두리 띠 밝기 최소값
    # (v0.11, api.md 16.4) 밝기 보정. 0이면 위의 절대값만 쓴다 (설정 파일에 키가 없을 때 = 예전 동작)
    border_ratio_max: float = 0.0     # 밝기: 테두리 ≤ max(max_border_gray, 바깥 × 이 값)
    min_contrast_ratio: float = 0.0   # 대비: (바깥 − 테두리) ≥ min(min_contrast, 바깥 × 이 값)
    clahe: bool = False               # 국소 대비 보정(CLAHE)한 화면에서도 후보를 찾는다 (검사 밝기는 원본)
    clahe_clip: float = 3.0           # CLAHE 세기 (클수록 대비를 세게 올림)
    edge_margin_px: float = 3.0       # 네 모서리가 화면 가장자리에서 이만큼 안쪽이어야 full_view
    crop_include_border: bool = False  # 보고 사진에 테두리 포함 여부
    capture_wait_s: float = 2.0       # 촬영 요청 뒤 좋은 장을 기다리는 최대 시간
    # (2026-12-05) '확실히 인식' = 테두리가 다 보이는 인식이 capture_stable_window_s 안에 capture_stable_count번,
    # 드론 기준 위치가 서로 capture_stable_cm 안. 1이면 예전처럼 첫 장을 바로 보냄
    capture_stable_count: int = 1
    capture_stable_window_s: float = 2.0
    capture_stable_cm: float = 4.0
    photo_jpeg_quality: int = 90      # 보고 사진 JPEG 품질 (LLM 판별용이라 영상([video] jpeg_quality)보다 높게)

    @property
    def outer_short_m(self) -> float:
        return (self.photo_short_cm + 2 * self.border_cm) / 100

    @property
    def outer_long_m(self) -> float:
        return (self.photo_long_cm + 2 * self.border_cm) / 100

    @property
    def inner_short_m(self) -> float:
        return self.photo_short_cm / 100

    @property
    def inner_long_m(self) -> float:
        return self.photo_long_cm / 100


@dataclass(frozen=True)
class TagPhotoConfig:
    """[tag_photo] mode 4: 태그 옆 고정 사진 (docs/api.md 16장). 사진 크기는 [inspect]."""
    anchor_tag_id: int = 6
    gap_cm: float = 0.0               # 태그 인쇄물 윗변 ~ 사진 바깥 테두리 간격
    border_max_offset_cm: float = 8.0  # 테두리 중심이 태그로 계산한 사진 중심에서 이보다 멀면 다른 물체로 봄
    tag_fix_max_age_s: float = 0.6    # (서버용, 연결 프로그램은 '그 장에서 측정한 자세'만 쓴다)
    tag_fallback_after_frac: float = 0.5  # 촬영 요청 뒤 capture_wait_s × 이 비율이 지나도 테두리를 못 쓰면 태그 기준으로 자름


@dataclass(frozen=True)
class DemoPhoto:
    """[[demo_photos]] 합성 카메라 지도에 그릴 검은 테두리 사진 (드론 없이 시험)."""
    center_m: tuple[float, float]
    long_axis_deg: float = 0.0        # 사진 위쪽(긴 변) 방향: 지도 위쪽 0°, 시계 +
    image: str = ""                   # 안쪽에 넣을 그림 (비우면 시험 그림을 그린다). 상대 경로는 프로젝트 폴더 기준

    def image_path(self) -> Path | None:
        if not self.image:
            return None
        p = Path(self.image)
        return p if p.is_absolute() else PROJECT_DIR / p


@dataclass(frozen=True)
class Settings:
    map_w_m: float
    map_h_m: float
    home_m: tuple[float, float]
    default_alt_m: float
    geo_corners: dict  # sw/se/nw/ne -> (lat, lon)
    # [video]
    send_fps: float
    send_width_px: int
    jpeg_quality: int
    max_frame_kb: int
    # [incident]
    method: str
    min_slot_px: float
    slot_margin_px: float
    still_s: float
    still_cm: float
    crop_width_px: int
    report_cooldown_s: float
    same_place_m: float
    max_photo_kb: int
    detect: bool
    # [bridge]
    server_url: str
    default_mode: str
    pose_send_hz: float
    synthetic_camera: str
    esp32_camera_url: str
    esp32_localization: str
    esp32_width_px: int
    esp32_height_px: int
    esp32_hfov_deg: float | None  # 설정에 없으면 None (요청 사항: 병합 세션에 키 추가 요청)
    # esp32 색·조명 보정 (조원 실물 XIAO 시험값, start_xiao_camera.ps1 -Localize와 같은 구성)
    esp32_hue_shift: int
    esp32_hue_band_width: int
    esp32_hue_tolerance: int
    esp32_saturation_tolerance: int
    esp32_value_tolerance: int
    esp32_illumination: str
    esp32_shadow_aware: bool
    tt_video_url: str
    tt_width_px: int
    tt_height_px: int
    tt_crop_top_left: bool
    tt_tag_roi: float
    extra_tags: bool
    tt_use_imu: bool
    tt_pitch_sign: float
    tt_roll_sign: float
    tt_tof_check_cm: float
    tt_tof_offset_cm: float
    drone_state_max_age_s: float
    tt_mount_yaw_deg: float
    esp32_mount_yaw_deg: float
    video_forward_up: bool
    tag_log: bool
    tag_log_every_s: float
    tilt_log_every_s: float
    tt_hfov_deg: float
    tt_camera_file: str
    photo_search_period_s: float
    slots: tuple[Slot, ...] = field(default_factory=tuple)
    source: Path | None = None
    ugv: UgvConfig = field(default_factory=UgvConfig)
    inspect: InspectConfig = field(default_factory=InspectConfig)
    demo_photos: tuple[DemoPhoto, ...] = field(default_factory=tuple)
    alert_tag_ids: tuple[int, ...] = DEFAULT_ALERT_TAG_IDS   # (v0.10) [incident] alert_tag_ids — mode 3 경보 태그
    tag_photo: TagPhotoConfig = field(default_factory=TagPhotoConfig)   # (v0.11) [tag_photo] mode 4

    @property
    def border_inspect(self) -> bool:
        """(v0.9) 검은 테두리 사진 확인을 쓰는지: [incident] method = "border"/"tag_photo" 이고 [inspect] enabled."""
        return self.method in PHOTO_MODES and self.inspect.enabled

    def tt_camera_path(self) -> Path | None:
        if not self.tt_camera_file:
            return None
        p = Path(self.tt_camera_file)
        return p if p.is_absolute() else PROJECT_DIR / p

    def mount_yaw(self, mode: str) -> float:
        """카메라 장착 각도: 드론 앞쪽 방향 = 카메라 화면 위쪽 방향 + 이 값 (도, 시계 방향 +)."""
        return self.esp32_mount_yaw_deg if mode == "esp32" else self.tt_mount_yaw_deg

    def frame_size(self, mode: str) -> tuple[int, int]:
        return (self.esp32_width_px, self.esp32_height_px) if mode == "esp32" else (self.tt_width_px, self.tt_height_px)


def _slots_up(teammate_slots: Path) -> dict[int, tuple[float, float]]:
    """조원 slots.json에서 슬롯별 up_xy (settings.toml에는 없음)."""
    import json
    try:
        doc = json.loads(teammate_slots.read_text(encoding="utf-8"))
        return {int(s["slot"]): tuple(map(float, s["up_xy"])) for s in doc["slots"]}
    except (OSError, ValueError, KeyError):
        return {}


def load(path: Path | str = DEFAULT_SETTINGS) -> Settings:
    path = Path(path)
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    m, home, lim, geo = raw["map"], raw["home"], raw["limits"], raw["geo"]
    video, inc, br = raw["video"], raw["incident"], raw["bridge"]
    ups = _slots_up(TEAMMATE_DIR / "data" / "maps" / "slots.json")
    slots = []
    for s in raw.get("photo_slots", []):
        n = int(s["slot"])
        slots.append(Slot(n, str(s["name"]), (s["center_cm"][0] / 100, s["center_cm"][1] / 100),
                          tuple((c[0] / 100, c[1] / 100) for c in s["corners_cm"]), ups.get(n)))
    method = str(inc.get("method", "border"))
    if method not in INCIDENT_METHODS:
        raise ValueError(f"[incident] method는 {INCIDENT_METHODS} 중 하나여야 합니다: {method}")
    alert_ids = parse_alert_tag_ids(inc.get("alert_tag_ids", DEFAULT_ALERT_TAG_IDS))
    if alert_ids is None:
        raise ValueError("[incident] alert_tag_ids는 0 이상 정수 목록이어야 합니다 (예: [0, 4, 16, 19])")
    mode = str(br["default_mode"])
    if mode not in MODES:
        raise ValueError(f"[bridge] default_mode는 {MODES} 중 하나여야 합니다: {mode}")
    return Settings(
        map_w_m=m["width_cm"] / 100, map_h_m=m["height_cm"] / 100,
        home_m=(home["x_cm"] / 100, home["y_cm"] / 100),
        default_alt_m=lim["default_alt_cm"] / 100,
        geo_corners={k: (geo[f"{k}_lat"], geo[f"{k}_lon"]) for k in ("sw", "se", "nw", "ne")},
        send_fps=float(video["send_fps"]), send_width_px=int(video["send_width_px"]),
        jpeg_quality=int(video["jpeg_quality"]), max_frame_kb=int(video["max_frame_kb"]),
        method=method, min_slot_px=float(inc["min_slot_px"]), slot_margin_px=float(inc["slot_margin_px"]),
        still_s=float(inc["still_s"]), still_cm=float(inc["still_cm"]), crop_width_px=int(inc["crop_width_px"]),
        report_cooldown_s=float(inc["report_cooldown_s"]), same_place_m=float(inc["same_place_m"]),
        max_photo_kb=int(inc["max_photo_kb"]), detect=bool(inc.get("detect", False)),
        server_url=str(br["server_url"]).rstrip("/"), default_mode=mode, pose_send_hz=float(br["pose_send_hz"]),
        synthetic_camera=str(br["synthetic_camera"]), esp32_camera_url=str(br["esp32_camera_url"]),
        esp32_localization=str(br["esp32_localization"]),
        esp32_width_px=int(br["esp32_width_px"]), esp32_height_px=int(br["esp32_height_px"]),
        esp32_hfov_deg=float(br["esp32_hfov_deg"]) if "esp32_hfov_deg" in br else None,
        esp32_hue_shift=int(br.get("esp32_hue_shift", 0)),
        esp32_hue_band_width=int(br.get("esp32_hue_band_width", 0)),
        esp32_hue_tolerance=int(br.get("esp32_hue_tolerance", 7)),
        esp32_saturation_tolerance=int(br.get("esp32_saturation_tolerance", 55)),
        esp32_value_tolerance=int(br.get("esp32_value_tolerance", 95)),
        esp32_illumination=str(br.get("esp32_illumination", "none")),
        esp32_shadow_aware=bool(br.get("esp32_shadow_aware", False)),
        tt_video_url=str(br["tt_video_url"]), tt_width_px=int(br["tt_width_px"]), tt_height_px=int(br["tt_height_px"]),
        tt_crop_top_left=bool(br.get("tt_crop_top_left", True)),
        tt_tag_roi=min(1.0, max(0.1, float(br.get("tt_tag_roi", 1.0)))),
        extra_tags=bool(br.get("extra_tags", False)),
        tt_use_imu=bool(br.get("tt_use_imu", True)),
        tt_pitch_sign=float(br.get("tt_pitch_sign", 1.0)),
        tt_roll_sign=float(br.get("tt_roll_sign", 1.0)),
        tt_tof_check_cm=float(br.get("tt_tof_check_cm", 0.0)),
        tt_tof_offset_cm=float(br.get("tt_tof_offset_cm", 0.0)),
        drone_state_max_age_s=float(br.get("drone_state_max_age_s", 0.3)),
        tt_mount_yaw_deg=float(br.get("tt_mount_yaw_deg", 0.0)),
        esp32_mount_yaw_deg=float(br.get("esp32_mount_yaw_deg", 0.0)),
        video_forward_up=bool(br.get("video_forward_up", True)),
        tag_log=bool(br.get("tag_log", False)),
        tag_log_every_s=float(br.get("tag_log_every_s", 0.5)),
        tilt_log_every_s=float(br.get("tilt_log_every_s", 1.0)),
        tt_hfov_deg=float(br["tt_hfov_deg"]), tt_camera_file=str(br.get("tt_camera_file", "")),
        photo_search_period_s=float(br["photo_search_period_s"]),
        slots=tuple(slots), source=path, ugv=_ugv(raw.get("ugv")),
        inspect=_inspect(raw.get("inspect")), demo_photos=_demo_photos(raw.get("demo_photos", [])),
        alert_tag_ids=alert_ids, tag_photo=_tag_photo(raw.get("tag_photo")),
    )


def parse_alert_tag_ids(v) -> tuple[int, ...] | None:
    """경보 태그 번호 목록 (설정 파일·서버 incident_mode 메시지 공통). 0 이상 정수 목록이 아니면 None. 중복은 뺀다."""
    if not isinstance(v, (list, tuple)):
        return None
    out = []
    for i in v:
        if isinstance(i, bool) or not isinstance(i, int) or i < 0:
            return None
        if i not in out:
            out.append(i)
    return tuple(out)


def _inspect(d: dict | None) -> InspectConfig:
    if not d:
        return InspectConfig()
    base = InspectConfig()
    cfg = InspectConfig(
        enabled=bool(d.get("enabled", True)),
        photo_short_cm=float(d.get("photo_short_cm", base.photo_short_cm)),
        photo_long_cm=float(d.get("photo_long_cm", base.photo_long_cm)),
        border_cm=float(d.get("border_cm", base.border_cm)),
        size_tol=float(d.get("size_tol", base.size_tol)),
        max_border_gray=float(d.get("max_border_gray", base.max_border_gray)),
        min_contrast=float(d.get("min_contrast", base.min_contrast)),
        border_ratio_max=float(d.get("border_ratio_max", base.border_ratio_max)),
        min_contrast_ratio=float(d.get("min_contrast_ratio", base.min_contrast_ratio)),
        clahe=bool(d.get("clahe", base.clahe)),
        clahe_clip=float(d.get("clahe_clip", base.clahe_clip)),
        edge_margin_px=float(d.get("edge_margin_px", base.edge_margin_px)),
        crop_include_border=bool(d.get("crop_include_border", base.crop_include_border)),
        capture_wait_s=float(d.get("capture_wait_s", base.capture_wait_s)),
        capture_stable_count=max(1, int(d.get("capture_stable_count", base.capture_stable_count))),
        capture_stable_window_s=float(d.get("capture_stable_window_s", base.capture_stable_window_s)),
        capture_stable_cm=float(d.get("capture_stable_cm", base.capture_stable_cm)),
        photo_jpeg_quality=int(d.get("photo_jpeg_quality", base.photo_jpeg_quality)))
    if not 0 < cfg.photo_short_cm <= cfg.photo_long_cm or cfg.border_cm <= 0:
        raise ValueError("[inspect] photo_short_cm ≤ photo_long_cm, border_cm > 0 이어야 합니다")
    if not (0 <= cfg.border_ratio_max < 1 and 0 <= cfg.min_contrast_ratio < 1):
        raise ValueError("[inspect] border_ratio_max, min_contrast_ratio는 0 이상 1 미만이어야 합니다 (0 = 절대값만)")
    return cfg


def _tag_photo(d: dict | None) -> TagPhotoConfig:
    if not d:
        return TagPhotoConfig()
    base = TagPhotoConfig()
    cfg = TagPhotoConfig(
        anchor_tag_id=int(d.get("anchor_tag_id", base.anchor_tag_id)),
        gap_cm=float(d.get("gap_cm", base.gap_cm)),
        border_max_offset_cm=float(d.get("border_max_offset_cm", base.border_max_offset_cm)),
        tag_fix_max_age_s=float(d.get("tag_fix_max_age_s", base.tag_fix_max_age_s)),
        tag_fallback_after_frac=float(d.get("tag_fallback_after_frac", base.tag_fallback_after_frac)))
    if cfg.anchor_tag_id < 0 or cfg.gap_cm < 0 or cfg.border_max_offset_cm <= 0:
        raise ValueError("[tag_photo] anchor_tag_id ≥ 0, gap_cm ≥ 0, border_max_offset_cm > 0 이어야 합니다")
    return cfg


def _demo_photos(items) -> tuple[DemoPhoto, ...]:
    return tuple(DemoPhoto((float(d["center_cm"][0]) / 100, float(d["center_cm"][1]) / 100),
                           float(d.get("long_axis_deg", 0.0)), str(d.get("image", "")))
                 for d in items)


def _ugv(u: dict | None) -> UgvConfig:
    if not u:
        return UgvConfig()
    cfg = UgvConfig(
        enabled=bool(u.get("enabled", True)), tag_id=int(u["tag_id"]),
        tag_size_m=float(u["tag_size_cm"]) / 100, height_m=float(u.get("height_cm", 0.0)) / 100,
        tag_yaw_deg=float(u.get("tag_yaw_deg", 0.0)),
        follow_distance_m=float(u.get("follow_distance_cm", 6.0)) / 100,
        max_tilt_deg=float(u.get("max_tilt_deg", 25.0)), log_every_s=float(u.get("log_every_s", 1.0)),
        max_height_err_m=float(u.get("max_height_err_cm", 8.0)) / 100)
    if cfg.tag_size_m <= 0:
        raise ValueError("[ugv] tag_size_cm는 0보다 커야 합니다")
    return cfg
