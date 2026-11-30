"""연결 프로그램 본체: 카메라 → 위치 계산 → 서버 (위치 · 사건 사진 · 실시간 영상 · 모드 전환).

스레드
- 입력(카메라)        : 최신 한 장만 보관 (sources.py)
- 영상 송신           : send_fps마다 최신 장을 JPEG로 → ws /vision/video (위치 계산이 느려도 멈추지 않음)
- HTTP 송신           : 위치·사건 POST (server_link.py)
- 처리(이 파일 main) : 최신 장만 골라 위치 계산 → 위치 POST(초당 최대 pose_send_hz) → 슬롯 촬영 판단(photo_search_period_s마다)
                        → UGV 태그 인식([ugv]): 로그·앱 영상 표시, 지도 위치는 POST /vision/ugv (차 위치)
                        → (v0.9) 검은 테두리 사진([incident] method = "border"): POST /vision/photo_rel,
                          서버 촬영 요청(photo_capture)이 오면 안쪽 사진을 펴서 POST /vision/incident (docs/api.md 14장)
                        → (v0.10) 사건 경보 모드 3가지 중 지금 모드의 보고만 한다 (docs/api.md 15장):
                          border = 검은 테두리 사진(위), slot = S1~S4 슬롯 촬영, tag = 경보 태그(화면 전체에서 alert_tag_ids를 보면 보고).
                          처음 모드 = [incident] method, 서버가 ws incident_mode를 보내면 다음 장부터 그 모드로 바꾼다.
"""
from __future__ import annotations

import argparse
import base64
import dataclasses
import json
import logging
import math
import os
import signal
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np

from . import config as cfgmod
from . import teammate
from .localizers import make_localizer
from .server_link import HttpSender, VideoLink, server_backend, short
from .border import BorderDetector, rectify
from .border import draw_overlay as draw_border_overlay
from .border import overlay_text as border_overlay_text
from .slots import make_capture
from .alert_tags import OVERLAY_HOLD_S, TagAlert, load_tag_centers
from .alert_tags import draw_overlay as draw_alert_overlay
from .alert_tags import overlay_text as alert_overlay_text
from .sources import FileSource, LocalTour, MjpegSource, ServerTruth, SyntheticSource, UdpH264Source
from .ugv import UgvDetector, UgvPath, draw_overlay, overlay_text

log = logging.getLogger("bridge")
MODE_LABEL = {"esp32": "ESP32 카메라", "tt_down": "TT 하단 카메라"}
INCIDENT_LABEL = {"border": "mode 1 검은 테두리 사진", "slot": "mode 2 S1~S4 슬롯", "tag": "mode 3 경보 태그",
                  "photo_finder": "조원 사진 찾기(시험용)"}
UGV_LOST_S = 0.5   # 이 시간 동안 안 보여야 "놓침"으로 로그 (따라가기 단계에서 [ugv] 설정으로 옮길 예정)
PHOTO_LOST_S = 0.5        # 검은 테두리 사진: 이 시간 동안 안 보여야 "놓침"으로 로그
PHOTO_LOG_EVERY_S = 1.0   # 검은 테두리 사진이 보이는 동안 [사진] 줄 출력 간격
NO_REF_HEIGHT_TOL = 0.5   # 높이 기준(거리 센서·위치 계산 높이)이 없을 때 비행 고도([limits] default_alt_cm) 대비 허용 비율 (느슨한 검사)


def encode_jpeg(img: np.ndarray, quality: int, max_kb: float | None = None, min_quality: int = 30) -> bytes:
    q = int(quality)
    while True:
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
        if not ok:
            raise ValueError("JPEG 인코딩 실패")
        data = buf.tobytes()
        if max_kb is None or len(data) <= max_kb * 1024 or q <= min_quality:
            return data
        q = max(min_quality, q - 10)


_ROTATE = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def video_frame(img: np.ndarray, width: int, mount_yaw_deg: float = 0.0, forward_up: bool = False) -> np.ndarray:
    """앱으로 보낼 화면. forward_up이면 드론 앞쪽이 화면 위로 오게 돌린다(위치 계산용 화면은 돌리지 않는다).

    드론 앞쪽 = 카메라 화면 위쪽 + mount_yaw_deg(시계 +) → 화면을 시계 방향으로 -mount_yaw_deg 돌리면 앞쪽이 위.
    """
    if forward_up:
        cw = round(-mount_yaw_deg) % 360
        if cw in _ROTATE:
            img = cv2.rotate(img, _ROTATE[cw])
    h, w = img.shape[:2]
    if max(w, h) > width:  # 세로로 돌린 화면도 긴 변을 width 이하로
        k = width / max(w, h)
        img = cv2.resize(img, (max(1, round(w * k)), max(1, round(h * k))), interpolation=cv2.INTER_AREA)
    return img


_screen_log = logging.getLogger("bridge.screen")  # [태그]·[자세] 줄을 파일에도 남김 (화면에는 print로)
_screen_log.propagate = False
LOG_DIR = cfgmod.PROJECT_DIR / "vision" / "logs"


def screen(line: str) -> None:
    """연결 프로그램 창에 한 줄 출력 + 로그 파일(vision/logs/bridge-날짜.log)에 기록."""
    print(line, flush=True)
    _screen_log.info(line)


def add_log_file(args) -> Path | None:
    """창 출력(상태 줄·[태그]·[자세])을 vision/logs/bridge-날짜.log에도 남긴다 (실물 시험 뒤 분석용).
    하루 한 파일, 실행마다 구분선. 자동 테스트 중에는 만들지 않는다."""
    import datetime as dt
    if "PYTEST_CURRENT_TEST" in os.environ:
        return None
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = LOG_DIR / f"bridge-{dt.date.today():%Y%m%d}.log"
        h = logging.FileHandler(path, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
        logging.getLogger().addHandler(h)
        _screen_log.addHandler(h)
        _screen_log.setLevel(logging.INFO)
        logging.getLogger().info("===== 연결 프로그램 시작 (인자: %s) =====", " ".join(sys.argv[1:]))
        return path
    except OSError as e:
        log.warning("로그 파일을 만들지 못했습니다: %s", e)
        return None


class Bridge:
    def __init__(self, s: cfgmod.Settings, args):
        self.s, self.args = s, args
        self.dry = bool(args.dry_run)
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.mode = args.mode or s.default_mode
        self.tag_log_on = s.tag_log if args.tag_log is None else args.tag_log
        self.tag_log_t, self.tag_log_last_ids = 0.0, []
        self.tilt_log_t = 0.0
        self.requested_mode: str | None = None
        self.synthetic = self._decide_synthetic()
        self.scene = None
        self.sources: dict[str, object] = {}
        self.source = None
        self.localizers: dict[str, object] = {}
        self.localizer = None
        # (v0.10) 사건 경보 모드 (docs/api.md 15장): 처음 = [incident] method, 서버 incident_mode로 바뀜
        self.incident_mode = s.method
        self.alert_tag_ids: tuple[int, ...] = tuple(s.alert_tag_ids)
        self.requested_incident: tuple[str, tuple[int, ...]] | None = None
        self.capture = self._make_capture(self.incident_mode)
        self.geo = None
        self.sender = HttpSender(s.server_url, self.dry)
        # (v0.9) 검은 테두리 사진 확인 (docs/api.md 14장). 모드를 실행 중에 바꿀 수 있어 [inspect] enabled면 늘 준비해 둔다
        self.border = BorderDetector(s.inspect) if s.inspect.enabled else None
        self.border_last = None
        self.border_was_seen = False
        self.border_seen_at = -1e9
        self.last_photo_rel_post = -1e9
        self.last_border_log = -1e9
        self._capture_req: tuple[str, float] | None = None   # (촬영 요청 id, 마감 시각 monotonic)
        self.video = VideoLink(s.server_url, self.request_mode, self.status_dict, self.dry,
                               on_drone_state=self.on_drone_state,
                               on_capture=self.request_capture if self.border is not None else None,
                               on_incident_mode=self.request_incident_mode)
        # (v0.10) mode 3 경보 태그 (docs/api.md 15.3)
        self.tag_alert = TagAlert(load_tag_centers(teammate.map_file("apriltag_map.json", s.extra_tags)),
                                  self.alert_tag_ids, s.report_cooldown_s)
        self.alert_last = None   # 마지막으로 본 경보 태그 (앱 영상 표시용 AlertSeen)
        self._drone_state: tuple[dict, float] | None = None  # (서버가 보낸 자세·높이, 받은 시각)
        self.last_status = None
        self.last_pose_post = -1e9
        self.last_photo_check = -1e9
        self.last_print = -1e9
        self.last_slot_print = -1e9
        self.counts = {"frames": 0, "poses": 0, "incidents": 0}
        self.last_result = None
        self.record_dir = Path(args.record_dir) if args.record_dir else None
        self.last_record = -1e9
        if self.record_dir:
            self.record_dir.mkdir(parents=True, exist_ok=True)
        self.save_dir = Path(args.save_dir) if args.save_dir else None
        if self.save_dir:
            self.save_dir.mkdir(parents=True, exist_ok=True)
        # UGV 인식 (따라가기 1단계)
        self.ugv = UgvDetector(s.ugv) if s.ugv.enabled else None
        self.ugv_last = None
        self.ugv_was_seen = False
        self.ugv_seen_at = -1e9
        self.last_ugv_post = -1e9
        self.last_ugv_rel_post = -1e9
        self.last_ugv_log = -1e9
        self.counts["ugv"] = 0
        self.counts["photo_seen"] = 0
        self.counts["photos"] = 0
        self.counts["alerts"] = 0

    # ------------------------------------------------------------ 설정 판단

    def _decide_synthetic(self) -> bool:
        want = self.args.synthetic or self.s.synthetic_camera
        if self.args.input:
            return False
        if want == "on":
            return True
        if want == "off":
            return False
        if self.args.truth or self.args.tour:
            return True
        backend = server_backend(self.s.server_url)
        if backend in ("mock", "sim"):
            log.info("서버 backend = %s → 합성 카메라 사용 (명세 12장)", backend)
            return True
        if backend is None:
            log.warning("서버(%s)에 연결할 수 없어 실제 카메라를 씁니다 (합성 카메라는 --synthetic on --tour로 시험)",
                        self.s.server_url)
        return False

    def _truth(self):
        a = self.args
        if a.truth:
            x, y = a.truth[0], a.truth[1]
            z = a.truth[2] if len(a.truth) > 2 else self.s.default_alt_m
            yaw = a.truth[3] if len(a.truth) > 3 else 0.0
            return LocalTour([(x, y)], z, 0.0, 0.0, yaw)
        if a.tour:
            if self.s.method == "border":
                spots = [d.center_m for d in self.s.demo_photos]
            elif self.s.method == "tag":   # (v0.10) 경보 태그 위 순회
                spots = [c for c in (self.tag_alert.center(i) for i in self.alert_tag_ids) if c is not None]
            else:
                spots = [sl.center_m for sl in self.s.slots]
            pts = [self.s.home_m] + spots
            return LocalTour(pts, self.s.default_alt_m, a.tour_speed, a.tour_hover)
        return ServerTruth(self.s.server_url)

    # ------------------------------------------------------------ 모드

    def _make_source(self, mode: str):
        s, a = self.s, self.args
        if a.input:
            return FileSource(Path(a.input), a.input_fps or s.send_fps, loop=not a.input_once, gray=(mode == "tt_down"))
        if self.synthetic:
            from .synthetic import MapScene, SyntheticCamera
            if self.scene is None:
                # (v0.9) [[demo_photos]] 검은 테두리 사진을 지도에 그린다. (v0.10) 경보 모드를 실행 중에 바꿀 수 있어
                # [inspect] enabled면 모드와 상관없이 늘 그린다 (다른 모드에서는 무시될 뿐)
                self.scene = MapScene(s.map_w_m, a.synthetic_map, s.extra_tags, s.demo_photos,
                                      s.inspect if s.inspect.enabled else None)
            w, h = s.frame_size(mode)
            if mode == "esp32":
                from localization.camera_simulator import CameraConfig
                hfov = s.esp32_hfov_deg or CameraConfig().hfov_deg
            else:
                hfov = s.tt_hfov_deg
            cam = SyntheticCamera(self.scene, w, h, hfov, color=(mode == "esp32"), seed=a.seed)
            fps = max(s.send_fps, s.pose_send_hz)
            truth = self._truth()
            label = f"({mode}, 참값: {'서버 /sim/truth' if isinstance(truth, ServerTruth) else '내장 경로'})"
            ugv = None
            if a.ugv:
                ux, uy = a.ugv[0], a.ugv[1]
                ugv = UgvPath(ux, uy, a.ugv[2] if len(a.ugv) > 2 else 0.0, a.ugv_circle, a.ugv_speed)
                label += f", UGV ({ux:.2f}, {uy:.2f})" + (f" 반지름 {a.ugv_circle:.2f}m 원 주행" if a.ugv_circle > 0 else "")
            elif isinstance(truth, ServerTruth) and s.ugv.enabled:
                ugv = truth.ugv_truth   # 서버 가짜 차(--car mock)의 실제 위치에 UGV 태그를 그린다
            return SyntheticSource(cam, truth, fps, label, s.mount_yaw(mode), ugv, s.ugv)
        if mode == "esp32":
            return MjpegSource(a.esp32_url or s.esp32_camera_url)
        return UdpH264Source(s.tt_video_url, (s.tt_width_px, s.tt_height_px), s.tt_crop_top_left)

    def request_mode(self, mode) -> None:
        """서버 vision_mode (ws 스레드에서 호출) → 처리 스레드가 다음 장 경계에서 바꾼다."""
        if mode not in cfgmod.MODES:
            log.warning("서버가 알 수 없는 모드를 보냈습니다: %r", mode)
            st = self.status_dict()
            st["message"] = f"알 수 없는 모드 {mode!r} — {st['message']}"
            self.video.send_status(st)
            return
        with self.lock:
            self.requested_mode = mode

    def switch_mode(self, mode: str, first: bool = False) -> None:
        """입력 카메라와 위치 계산을 통째로 바꾼다 (이전 모드의 추적 상태는 버림)."""
        with self.lock:
            if self.requested_mode == mode:
                self.requested_mode = None
        if self.source is not None:
            self.source.stop()
        self.mode = mode
        if mode not in self.localizers:
            log.info("[%s] 위치 계산 준비 중…", mode)
            self.localizers[mode] = make_localizer(mode, self.s, self.args.tt_upscale, self.synthetic)
        self.localizer = self.localizers[mode]
        self.localizer.reset()
        self.capture.reset()
        self.last_result = None
        self.border_last = None
        self.source = self._make_source(mode)
        self.source.start()
        log.info("%s 모드 %s: %s", "시작" if first else "전환 →", mode, MODE_LABEL[mode])
        self.push_status(force=True)

    # ------------------------------------------------------------ (v0.10) 사건 경보 모드

    def _make_capture(self, mode: str):
        """슬롯 촬영기: slot(·photo_finder) 모드에서만 실제로 동작, 나머지는 NoCapture."""
        return make_capture(dataclasses.replace(self.s, method=mode))

    def request_incident_mode(self, mode, alert_tag_ids=None) -> None:
        """서버 incident_mode (ws 스레드에서 호출) → 처리 스레드가 다음 장 경계에서 바꾼다 (apply_incident_mode)."""
        if mode not in cfgmod.INCIDENT_MODES:
            log.warning("서버가 알 수 없는 사건 경보 모드를 보냈습니다: %r (지금 모드 %s 유지)", mode, self.incident_mode)
            return
        if alert_tag_ids is None:
            ids = self.alert_tag_ids
        else:
            ids = cfgmod.parse_alert_tag_ids(alert_tag_ids)
            if ids is None:
                log.warning("서버가 보낸 alert_tag_ids가 이상합니다: %r (지금 목록 %s 유지)", alert_tag_ids,
                            list(self.alert_tag_ids))
                ids = self.alert_tag_ids
        with self.lock:
            self.requested_incident = (mode, tuple(ids))

    def apply_incident_mode(self) -> None:
        """처리 스레드: 서버가 바꾼 사건 경보 모드를 적용 (장과 장 사이에서만 부른다)."""
        with self.lock:
            req, self.requested_incident = self.requested_incident, None
        if req is None:
            return
        mode, ids = req
        if mode == self.incident_mode and ids == self.alert_tag_ids:
            return   # 연결 직후마다 같은 값이 다시 온다 → 기록을 비우지 않는다
        self.set_incident_mode(mode, ids)

    def set_incident_mode(self, mode: str, ids) -> None:
        """사건 경보 모드 전환. 이전 모드의 상태(슬롯 쉬는 시간·사진 추적·알린 태그)는 버린다."""
        prev = self.incident_mode
        self.incident_mode, self.alert_tag_ids = mode, tuple(ids)
        self.capture = self._make_capture(mode)
        self.border_last, self.border_was_seen = None, False
        if mode != "border":
            with self.lock:
                if self._capture_req is not None:
                    log.info("[사진] 경보 모드가 바뀌어 촬영 요청 %s를 버립니다", self._capture_req[0])
                self._capture_req = None
        self.tag_alert.set_ids(self.alert_tag_ids)
        self.tag_alert.reset()
        self.alert_last = None
        extra = f" (경보 태그 {', '.join(map(str, self.alert_tag_ids))})" if mode == "tag" else ""
        log.info("사건 경보 모드 %s → %s: %s%s", prev, mode, INCIDENT_LABEL.get(mode, mode), extra)
        if mode == "border" and self.border is None:
            log.warning("[inspect] enabled = false라 mode 1(검은 테두리 사진)은 아무것도 보고하지 않습니다")
        self.push_status(force=True)

    def status_dict(self) -> dict:
        if self.source is None:
            return {"type": "bridge_status", "mode": self.mode, "camera_ok": False, "message": "준비 중",
                    "incident_mode": self.incident_mode}
        ok, msg = self.source.status()
        return {"type": "bridge_status", "mode": self.mode, "camera_ok": bool(ok), "message": msg,
                "incident_mode": self.incident_mode}

    def push_status(self, force: bool = False) -> None:
        st = self.status_dict()
        key = (st["mode"], st["camera_ok"], st["message"], st["incident_mode"])
        if force or key != self.last_status:
            self.last_status = key
            self.video.send_status(st)

    # ------------------------------------------------------------ 영상

    def _video_loop(self):
        period = 1.0 / self.s.send_fps
        last_id, nxt = 0, time.monotonic()
        stat_t, n, nbytes, size = time.monotonic(), 0, 0, None
        while not self.stop_event.is_set():
            src = self.source
            f = src.frames.latest() if src is not None else None
            if f is not None and f.id != last_id:
                last_id = f.id
                u = self.ugv_last
                if u is not None and f.mono - u.t > 0.5:   # 오래된 인식 결과는 그리지 않음
                    u = None
                img = draw_overlay(f.image, u) if u is not None else f.image
                inc_mode = self.incident_mode
                b = self.border_last if inc_mode == "border" else None
                if b is not None and f.mono - b.t > 0.5:
                    b = None
                if b is not None and b.seen:
                    img = draw_border_overlay(img, b)   # 검은 테두리 사진 (초록 = 전체 보임, 노랑 = 일부)
                al = self.alert_last if inc_mode == "tag" else None
                if al is not None and f.mono - al.t > OVERLAY_HOLD_S:
                    al = None
                if al is not None:
                    img = draw_alert_overlay(img, al)   # (v0.10) 경보 태그 = 빨간 굵은 사각형
                img = video_frame(img, self.s.send_width_px, self.s.mount_yaw(self.mode), self.s.video_forward_up)
                row = 0
                if self.ugv is not None:
                    img = overlay_text(img, u)   # 0.5초 안에 본 UGV면 숫자, 아니면 빨간 "UGV --"
                    row = 1
                if self.border is not None and inc_mode == "border":
                    img = border_overlay_text(img, b, row=row)
                elif inc_mode == "tag":
                    img = alert_overlay_text(img, al, row=row)
                jpg = encode_jpeg(img, self.s.jpeg_quality, self.s.max_frame_kb)
                size = (img.shape[1], img.shape[0], "흑백" if img.ndim == 2 else "컬러")
                if self.dry:
                    self.video.sent_frames += 1
                if self.dry or self.video.send_jpeg(jpg):
                    n += 1
                    nbytes += len(jpg)
            now = time.monotonic()
            if self.dry and now - stat_t >= self.args.print_every and n:
                print(f"[dry-run] ws /vision/video 바이너리 JPEG {size[0]}x{size[1]} {size[2]}, "
                      f"평균 {nbytes / n / 1024:.1f}KB × {n / (now - stat_t):.1f}장/초", flush=True)
                stat_t, n, nbytes = now, 0, 0
            elif not self.dry and now - stat_t >= 10:
                stat_t, n, nbytes = now, 0, 0
            nxt += period
            d = nxt - time.monotonic()
            if d < -period:
                nxt = time.monotonic()
            self.stop_event.wait(max(0.0, d))

    # ------------------------------------------------------------ 처리

    def _geo(self):
        if self.geo is None:
            from geo import MapGeo  # 조원 geo.py (지도 m → 위도·경도)
            self.geo = MapGeo(cfgmod.PROJECT_DIR / "KAIST_map.osm", self.s.map_w_m)
        return self.geo

    def drone_yaw(self, res) -> float:
        """위치 계산이 주는 yaw는 카메라 화면 위쪽 방향 → 장착 각도를 더해 드론 앞쪽 방향으로 바꾼다."""
        return (res.yaw_deg + self.s.mount_yaw(self.mode)) % 360

    def pose_payload(self, res, ts: float) -> dict:
        p = {"x_m": round(res.x_m, 4), "y_m": round(res.y_m, 4), "yaw_deg": round(self.drone_yaw(res), 1),
             "confidence": round(res.confidence, 3), "ts": round(ts, 3), "mode": self.mode}
        if res.z_m is not None:
            p["z_m"] = round(res.z_m, 3)
        return p

    def incident_payload(self, cap, res, ts: float) -> dict:
        lat, lon = self._geo().map_to_latlon(*cap.center_m)
        drone = {"x_m": round(res.x_m, 4), "y_m": round(res.y_m, 4)}
        if res.z_m is not None:
            drone["z_m"] = round(res.z_m, 4)
        jpg = encode_jpeg(cap.crop, self.s.jpeg_quality, self.s.max_photo_kb)
        return {"ts": round(ts, 3), "mode": self.mode, "method": cap.method, "slot": cap.slot, "place": cap.place,
                "x_m": round(cap.center_m[0], 4), "y_m": round(cap.center_m[1], 4),
                "lat": round(lat, 7), "lon": round(lon, 7), "drone": drone,
                "photo_jpeg_b64": base64.b64encode(jpg).decode("ascii"), "detection": None}

    def record(self, f) -> None:
        """--record-dir: 받은 원본 화면을 record_every초마다 PNG로 저장 (카메라 보정·오프라인 시험용)."""
        if self.record_dir is None or f.mono - self.last_record < self.args.record_every:
            return
        self.last_record = f.mono
        h, w = f.image.shape[:2]
        path = self.record_dir / f"{self.mode}_{w}x{h}_{time.strftime('%Y%m%d_%H%M%S')}_{f.id:05d}.png"
        ok, buf = cv2.imencode(".png", f.image)
        if ok:
            path.write_bytes(buf.tobytes())
            log.info("저장: %s", path.name)

    def on_drone_state(self, msg: dict) -> None:
        self._drone_state = (msg, time.monotonic())

    def drone_state(self) -> dict | None:
        """최근 drone_state ([bridge] drone_state_max_age_s 안의 것만). 오래되면 None → 기울기·높이 검사 없이 계산."""
        ds = self._drone_state
        if ds is None or time.monotonic() - ds[1] > self.s.drone_state_max_age_s:
            return None
        return ds[0]

    def drone_state_text(self) -> str:
        """창 출력용 TT 자세·높이 (기울기 부호·거리 센서 확인용)."""
        ds = self.drone_state()
        if not ds:
            return "TT 자세 정보 없음 (서버를 새 코드로 다시 켰는지, 드론이 연결됐는지 확인)"
        parts = []
        if "pitch_deg" in ds:
            parts.append(f"앞뒤(pitch) {ds['pitch_deg']:+.0f}°")
        if "roll_deg" in ds:
            parts.append(f"좌우(roll) {ds['roll_deg']:+.0f}°")
        if "tof_cm" in ds:
            parts.append(f"거리센서 {ds['tof_cm']:.0f}cm")
        if "h_cm" in ds:
            parts.append(f"이륙기준 높이 {ds['h_cm']:.0f}cm")
        return "TT " + " ".join(parts) if parts else "TT 자세 값 없음"

    def tag_log(self, res) -> None:
        """태그 인식 시험용 창 출력 ([bridge] tag_log 또는 --tag-log).

        태그가 보이면 tag_log_every_s마다 한 줄(번호·화면 속 크기·계산된 위치·높이·방향),
        안 보이게 되면 한 번 '태그 없음'. 같은 내용이 계속되면 간격을 지켜 찍는다.
        """
        if not self.tag_log_on:
            return
        now = time.monotonic()
        seen = res.tag_seen or []
        skipped = f"  (가장자리라 뺌: ID {', '.join(str(i) for i in res.tag_ignored)})" if res.tag_ignored else ""
        if res.height_reject:
            skipped += f"  (높이 불일치로 버림: 카메라 {res.height_reject[0]}cm / 거리센서 {res.height_reject[1]}cm)"
        if self.mode == "tt_down" and not res.imu_used:
            skipped += "  (기울기 정보 없음)"
        if self.mode == "tt_down":
            skipped += f"  [{self.drone_state_text()}]"
        has_reason = bool(res.tag_ignored or res.height_reject)  # 기울기 표시만 있는 경우는 출력할 이유가 아님
        if not seen:
            if (not has_reason and self.mode == "tt_down" and now - self.tilt_log_t >= self.s.tilt_log_every_s):
                self.tilt_log_t = now
                screen(f"[자세] {time.strftime('%H:%M:%S')} 태그 없음 | {self.drone_state_text()}")
            if has_reason and now - self.tag_log_t >= self.s.tag_log_every_s:
                self.tag_log_t = now
                screen(f"[태그] {time.strftime('%H:%M:%S')} [{self.mode}] 가운데 영역 태그 없음{skipped}")
            if self.tag_log_last_ids:
                screen(f"[태그] {time.strftime('%H:%M:%S')} 태그 없음 (마지막: ID "
                      f"{', '.join(str(i) for i in self.tag_log_last_ids)})")
                self.tag_log_last_ids = []
            return
        ids = [i for i, _ in seen]
        if ids == self.tag_log_last_ids and now - self.tag_log_t < self.s.tag_log_every_s:
            return
        self.tag_log_t, self.tag_log_last_ids = now, ids
        tags = "  ".join(f"ID {i}({side:.0f}px)" for i, side in seen)
        if res.ok:
            z = f" 높이 {res.z_m * 100:.0f}cm" if res.z_m is not None else ""
            pose = (f"위치 ({res.x_m * 100:.1f}, {res.y_m * 100:.1f}) cm{z} 방향 {round(self.drone_yaw(res)) % 360}°"
                    f" [{'측정' if res.measured else '예측'}]")
        else:
            pose = f"위치 계산 안 됨 ({res.status})"
        screen(f"[태그] {time.strftime('%H:%M:%S')} [{self.mode}] {tags} | {pose}{skipped}")

    def ugv_map_ok(self, u, res) -> bool:
        """UGV 지도 위치를 서버로 보내도 되는지: 이 장에서 드론 위치를 실제로 측정했고(예측값 아님),
        추정 태그 높이가 설정과 맞을 때만. 이륙·하강 중에는 드론 위치가 늦게 따라와 십수 cm 틀린 값이 나왔다(시험)."""
        if not (u.seen and u.map_x_m is not None and res.ok and res.measured):
            return False
        if u.top_height_m is not None and abs(u.top_height_m - self.s.ugv.height_m) > self.s.ugv.max_height_err_m:
            return False
        return True

    def process_ugv(self, f, res) -> None:
        """UGV 태그 인식 → 로그 (1단계). 위치 계산이 찾은 태그를 그대로 쓰므로 추가 계산은 거의 없다."""
        h, w = f.image.shape[:2]
        K, dist = self.localizer.camera_matrix(w, h)
        u = self.ugv.measure(f.mono, K, dist, self.s.mount_yaw(self.mode), tags=res.tags, image=f.image,
                             drone=res if res.ok else None)
        self.ugv_last = u
        if u.seen:
            self.counts["ugv"] += 1
            self.ugv_seen_at = f.mono
        # (v0.8) 지도 위치까지 나온 인식만 서버로 (차 위치 표시·경로 기준점, docs/api.md 13.3). 위치와 같은 빈도 상한
        if self.ugv_map_ok(u, res) and f.mono - self.last_ugv_post >= 1.0 / self.s.pose_send_hz:
            self.last_ugv_post = f.mono
            self.sender.send_ugv({"x_m": round(u.map_x_m, 4), "y_m": round(u.map_y_m, 4),
                                  "yaw_deg": round(u.map_yaw_deg, 1), "ts": round(f.ts, 3), "mode": self.mode,
                                  "forward_m": round(u.forward_m, 4), "right_m": round(u.right_m, 4)})
        # (v0.8) 따라가기용 드론 기준 상대 위치: 드론 지도 위치를 몰라도 보낸다 (docs/api.md 13.5)
        if u.seen and u.forward_m is not None and f.mono - self.last_ugv_rel_post >= 1.0 / self.s.pose_send_hz:
            self.last_ugv_rel_post = f.mono
            self.sender.send_ugv_rel({"forward_m": round(u.forward_m, 4), "right_m": round(u.right_m, 4),
                                      "rel_yaw_deg": round(u.rel_yaw_deg, 1), "ts": round(f.ts, 3), "mode": self.mode})
        if u.seen and not self.ugv_was_seen:
            self.ugv_was_seen = True
            log.info("[UGV] 찾음 — %s", u.line())
            self.last_ugv_log = f.mono
        elif not u.seen and self.ugv_was_seen and f.mono - self.ugv_seen_at >= UGV_LOST_S:
            self.ugv_was_seen = False   # 한두 장 놓친 건 무시 (실물 영상은 깜빡임이 있다)
            log.info("[UGV] 놓침 (%.1f초째 안 보임)%s", f.mono - self.ugv_seen_at, f" — {u.status}" if u.status else "")
        every = self.s.ugv.log_every_s
        if u.seen and every > 0 and f.mono - self.last_ugv_log >= every:
            self.last_ugv_log = f.mono
            truth = ""
            if f.ugv_truth is not None and u.map_x_m is not None:
                tx, ty, tyaw = f.ugv_truth
                err = np.hypot(u.map_x_m - tx, u.map_y_m - ty) * 100
                dyaw = (u.map_yaw_deg - tyaw + 180) % 360 - 180
                truth = f"  | 참값 ({tx:.3f}, {ty:.3f}) → 오차 {err:.1f}cm, yaw {dyaw:+.1f}°"
            log.info("[UGV] %s%s", u.line(), truth)

    # ------------------------------------------------------------ (v0.9) 검은 테두리 사진 확인

    def request_capture(self, cap_id) -> None:
        """서버 촬영 요청 photo_capture (ws 스레드에서 호출) → 처리 스레드가 capture_wait_s 안에 좋은 장을 골라 보낸다."""
        cap_id = str(cap_id) if cap_id is not None else ""
        with self.lock:
            # 아직 적용 전인 모드 전환 요청도 본다 (incident_mode 바로 뒤에 photo_capture가 올 수 있다)
            mode = self.requested_incident[0] if self.requested_incident is not None else self.incident_mode
            if mode != "border":
                log.warning("[사진] 촬영 요청 %s 무시: 지금 경보 모드가 %s라 검은 테두리 사진 촬영을 하지 않습니다",
                            cap_id or "(id 없음)", INCIDENT_LABEL.get(mode, mode))
                return
            self._capture_req = (cap_id, time.monotonic() + self.s.inspect.capture_wait_s)
        log.info("[사진] 촬영 요청 %s — %.1f초 안에 테두리가 다 보이는 장을 찾아 보냅니다", cap_id or "(id 없음)",
                 self.s.inspect.capture_wait_s)

    def capture_tick(self, now: float) -> None:
        """촬영 요청 마감 확인: 마감까지 좋은 장이 없으면 보내지 않는다 (서버가 capture_timeout_s로 실패 처리)."""
        with self.lock:
            req = self._capture_req
            if req is None or now <= req[1]:
                return
            self._capture_req = None
        b = self.border_last
        why = "사진이 안 보임" if b is None or not b.seen else "테두리가 화면 가장자리에 걸림"
        log.warning("[사진] 촬영 요청 %s: %.1f초 안에 테두리가 다 보이는 장이 없어 보내지 않습니다 (%s)",
                    req[0], self.s.inspect.capture_wait_s, why)

    def border_ref_height(self, res) -> tuple[float | None, float | None]:
        """크기 검사용 카메라~바닥 높이 기준과 허용 비율.
        TT 거리 센서(서버 drone_state) → 위치 계산 높이 → (둘 다 없으면) 비행 고도를 느슨하게(NO_REF_HEIGHT_TOL)."""
        ds = self.drone_state()
        if ds and "tof_cm" in ds and 15.0 <= float(ds["tof_cm"]) <= 400.0:
            tilt = math.radians(max(abs(ds.get("pitch_deg", 0.0)), abs(ds.get("roll_deg", 0.0))))
            return (float(ds["tof_cm"]) * math.cos(tilt) + self.s.tt_tof_offset_cm) / 100.0, None
        if res is not None and res.ok and res.z_m is not None and res.z_m > 0:
            return float(res.z_m), None
        return self.s.default_alt_m, NO_REF_HEIGHT_TOL

    def border_incident_payload(self, b, res, image, ts: float, cap_id: str) -> dict:
        """POST /vision/incident 본문 (명세 9.1 + 14.3: method border, capture_id, slot·place null)."""
        crop = rectify(image, b, self.s.inspect, self.s.crop_width_px)
        jpg = encode_jpeg(crop, self.s.inspect.photo_jpeg_quality, self.s.max_photo_kb)
        p = {"ts": round(ts, 3), "mode": self.mode, "method": "border", "capture_id": cap_id,
             "slot": None, "place": None}
        if b.x_m is not None and b.y_m is not None:
            p["x_m"], p["y_m"] = round(b.x_m, 4), round(b.y_m, 4)
            try:
                lat, lon = self._geo().map_to_latlon(b.x_m, b.y_m)
                p["lat"], p["lon"] = round(lat, 7), round(lon, 7)
            except Exception as e:   # 위경도는 없어도 서버가 x_m, y_m으로 채운다
                log.debug("위경도 계산 실패: %s", e)
        if res is not None and res.ok:
            drone = {"x_m": round(res.x_m, 4), "y_m": round(res.y_m, 4)}
            if res.z_m is not None:
                drone["z_m"] = round(res.z_m, 4)
            p["drone"] = drone
        p["photo_jpeg_b64"] = base64.b64encode(jpg).decode("ascii")
        p["detection"] = None
        return p

    def process_border(self, f, res) -> None:
        """검은 테두리 사진 찾기 → POST /vision/photo_rel, 로그, 촬영 요청이 있으면 사진 보고."""
        h, w = f.image.shape[:2]
        K, dist = self.localizer.camera_matrix(w, h)
        ref, ref_tol = self.border_ref_height(res)
        b = self.border.measure(f.image, f.mono, K, dist, self.s.mount_yaw(self.mode),
                                drone=res if res.ok else None, ref_height_m=ref, ref_tol=ref_tol)
        self.border_last = b
        if b.seen:
            self.counts["photo_seen"] += 1
            self.border_seen_at = f.mono
            # 드론 기준 위치는 드론 지도 위치를 몰라도 보낸다 (명세 14.2). 위치와 같은 빈도 상한
            if f.mono - self.last_photo_rel_post >= 1.0 / self.s.pose_send_hz:
                self.last_photo_rel_post = f.mono
                self.sender.send_photo_rel(b.payload(f.ts, self.mode))
        if b.seen and not self.border_was_seen:
            self.border_was_seen = True
            self.last_border_log = f.mono
            log.info("[사진] 찾음 — %s", b.line())
        elif not b.seen and self.border_was_seen and f.mono - self.border_seen_at >= PHOTO_LOST_S:
            self.border_was_seen = False   # 한두 장 놓친 건 무시
            log.info("[사진] 놓침 (%.1f초째 안 보임)%s", f.mono - self.border_seen_at, f" — {b.status}" if b.status else "")
        elif b.seen and f.mono - self.last_border_log >= PHOTO_LOG_EVERY_S:
            self.last_border_log = f.mono
            log.info("[사진] %s", b.line())
        # 촬영 요청이 있으면 테두리가 다 보이는 첫 장을 펴서 보낸다
        with self.lock:
            req = self._capture_req
            if req is not None and b.seen and b.full_view and time.monotonic() <= req[1]:
                self._capture_req = None
            else:
                req = None
        if req is None:
            return
        payload = self.border_incident_payload(b, res, f.image, f.ts, req[0])
        self.counts["photos"] += 1
        self.counts["incidents"] += 1
        where = f"지도 ({b.x_m:.3f}, {b.y_m:.3f}) m" if b.x_m is not None else "지도 위치 모름"
        log.info("[사진] 촬영 %s 보냄: 높이 %.0fcm, 위쪽 = %s, %s", req[0], b.height_m * 100,
                 "지도 위쪽" if b.axis_map_deg is not None else "드론 앞쪽", where)
        if self.save_dir:
            name = f"{time.strftime('%H%M%S')}_{self.mode}_{req[0] or 'photo'}.jpg"
            (self.save_dir / name).write_bytes(base64.b64decode(payload["photo_jpeg_b64"]))
            log.info("  저장: %s", self.save_dir / name)
        self.sender.send_incident(payload)

    # ------------------------------------------------------------ (v0.10) mode 3 경보 태그

    def tag_incident_payload(self, tag_id: int, res, image, ts: float) -> dict:
        """POST /vision/incident 본문 (명세 9.1 + 15.3: method tag, tag_id, 사진 = 그 장 전체를 앱 영상과 같은 방향으로)."""
        h, w = image.shape[:2]
        photo = video_frame(image, max(w, h), self.s.mount_yaw(self.mode), self.s.video_forward_up)   # 크기는 그대로
        jpg = encode_jpeg(photo, self.s.jpeg_quality, self.s.max_photo_kb)
        p = {"ts": round(ts, 3), "mode": self.mode, "method": "tag", "tag_id": int(tag_id), "slot": None, "place": None}
        c = self.tag_alert.center(tag_id)
        if c is not None:
            p["x_m"], p["y_m"] = round(c[0], 4), round(c[1], 4)
            try:
                lat, lon = self._geo().map_to_latlon(*c)
                p["lat"], p["lon"] = round(lat, 7), round(lon, 7)
            except Exception as e:   # 위경도는 없어도 서버가 x_m, y_m으로 채운다
                log.debug("위경도 계산 실패: %s", e)
        if res is not None and res.ok:
            drone = {"x_m": round(res.x_m, 4), "y_m": round(res.y_m, 4)}
            if res.z_m is not None:
                drone["z_m"] = round(res.z_m, 4)
            p["drone"] = drone
        p["photo_jpeg_b64"] = base64.b64encode(jpg).decode("ascii")
        p["detection"] = None
        return p

    def process_tag_alert(self, f, res) -> None:
        """화면 전체의 태그 중 경보 태그가 있으면 보고 (같은 태그는 report_cooldown_s에 한 번)."""
        found = self.tag_alert.frame_tags(f.image, res.tags)
        seen = self.tag_alert.seen(found, f.mono)
        if seen.tags:
            self.alert_last = seen
        for tid in self.tag_alert.due(seen, f.mono):
            payload = self.tag_incident_payload(tid, res, f.image, f.ts)
            self.counts["alerts"] += 1
            self.counts["incidents"] += 1
            c = self.tag_alert.center(tid)
            where = f"태그 지도 위치 ({c[0] * 100:.1f}, {c[1] * 100:.1f}) cm" if c else "지도에 없는 태그"
            screen(f"[경보 태그] {time.strftime('%H:%M:%S')} [{self.mode}] {tid}번 인식 → 서버에 보고 ({where}). "
                   f"같은 태그는 {self.s.report_cooldown_s:g}초 뒤에 다시 보고")
            if self.save_dir:
                name = f"{time.strftime('%H%M%S')}_{self.mode}_tag{tid}.jpg"
                (self.save_dir / name).write_bytes(base64.b64decode(payload["photo_jpeg_b64"]))
                log.info("  저장: %s", self.save_dir / name)
            self.sender.send_incident(payload)

    def process_frame(self, f) -> None:
        self.apply_incident_mode()   # (v0.10) 서버가 바꾼 경보 모드는 장 경계에서 적용
        self.record(f)
        res = self.localizer.process(f.image, f.mono, self.drone_state())
        self.last_result = res
        self.tag_log(res)
        self.counts["frames"] += 1
        if self.ugv is not None:
            self.process_ugv(f, res)
        if self.border is not None and self.incident_mode == "border":
            self.process_border(f, res)
        if self.incident_mode == "tag":
            self.process_tag_alert(f, res)
        now = time.monotonic()
        self.capture.on_pose(f.mono, res.x_m if res.ok else None, res.y_m if res.ok else None)
        if res.ok and now - self.last_pose_post >= 1.0 / self.s.pose_send_hz:
            self.last_pose_post = now
            payload = self.pose_payload(res, f.ts)
            self.sender.send_pose(payload)
            self.counts["poses"] += 1
            if self.dry and now - self.last_print >= self.args.print_every:
                self.last_print = now
                truth = ""
                if f.truth is not None:
                    tx, ty, tz, tyaw = f.truth
                    err = np.hypot(res.x_m - tx, res.y_m - ty) * 100
                    dyaw = (self.drone_yaw(res) - tyaw + 180) % 360 - 180
                    truth = f"  | 참값 ({tx:.3f}, {ty:.3f}) yaw {tyaw:.0f} → 오차 {err:.1f}cm, yaw {dyaw:+.1f}°"
                print(f"[dry-run] POST /vision/pose {json.dumps(payload)}  ({res.status}, {res.ms:.0f}ms){truth}",
                      flush=True)
        if now - self.last_photo_check >= self.s.photo_search_period_s:
            self.last_photo_check = now
            # 이 장에서 실제로 측정한 자세만 (예측값·추적기가 튄 값으로 자르면 사진이 어긋난다 — 시험 결과)
            if res.ok and res.measured and self.capture.method == "slot" and (self.dry or self.args.verbose)                     and now - self.last_slot_print >= self.args.print_every:
                seen = [d for d in self.capture.evaluate(res.view, f.mono) if d["reason"] not in ("화면 밖", "카메라 뒤")]
                if seen:
                    self.last_slot_print = now
                    print("[슬롯] " + ", ".join(f"S{d['slot']} {'조건 충족' if d['ok'] else d['reason']}" for d in seen),
                          flush=True)
            if res.ok and res.measured:
                if self.capture.method == "photo_finder":
                    caps = self.capture.check(f.image, res.view, f.mono, res.tags, res.quads)
                else:
                    caps = self.capture.check(f.image, res.view, f.mono)
                for cap in caps:
                    payload = self.incident_payload(cap, res, f.ts)
                    self.counts["incidents"] += 1
                    log.info("사건 사진: 슬롯 %s (%s), 사진 %dx%d %s", cap.slot, cap.place, cap.crop.shape[1],
                             cap.crop.shape[0], cap.info)
                    if self.save_dir:
                        name = f"{time.strftime('%H%M%S')}_{self.mode}_S{cap.slot}.jpg"
                        (self.save_dir / name).write_bytes(base64.b64decode(payload["photo_jpeg_b64"]))
                        log.info("  저장: %s", self.save_dir / name)
                    self.sender.send_incident(payload)

    def _print_status(self):
        ok, msg = self.source.status() if self.source else (False, "")
        r = self.last_result
        pose = "위치 없음" if r is None or not r.ok else f"({r.x_m:.3f}, {r.y_m:.3f}) m yaw {r.yaw_deg:.0f}° {r.status}"
        st = self.sender.stats
        reply = self.sender.last_pose_reply
        ugv = ""
        if self.ugv is not None:
            u = self.ugv_last
            ugv = f" | UGV {'보임' if u is not None and u.seen else '안 보임'} (인식 {self.counts['ugv']}장)"
        ugv += f" | 경보모드 {self.incident_mode}"
        if self.border is not None and self.incident_mode == "border":
            b = self.border_last
            ugv += (f" | 사진 {'보임' if b is not None and b.seen else '안 보임'} (인식 {self.counts['photo_seen']}장, "
                    f"촬영 {self.counts['photos']})")
        elif self.incident_mode == "tag":
            a = self.alert_last
            now_seen = a is not None and time.monotonic() - a.t <= OVERLAY_HOLD_S
            ugv += (f" | 경보 태그 {list(self.alert_tag_ids)} {'보임 ' + str(a.ids) if now_seen else '안 보임'}"
                    f" (보고 {self.counts['alerts']})")
        log.info("[%s] 카메라 %s %s | %s | 위치 보냄 %d (ok %d) 서버응답 %s | 영상 %d장 | 사건 %d | %s%s",
                 self.mode, "OK" if ok else "없음", msg, pose, st["pose_sent"], st["pose_ok"], reply,
                 self.video.sent_frames, self.counts["incidents"], self.drone_state_text(), ugv)

    def run(self) -> None:
        self.sender.start()
        self.switch_mode(self.mode, first=True)
        self.video.start()
        threading.Thread(target=self._video_loop, name="video-out", daemon=True).start()
        t_end = time.monotonic() + self.args.seconds if self.args.seconds else None
        last_id, last_status_print = 0, time.monotonic()
        try:
            while not self.stop_event.is_set():
                with self.lock:
                    req, self.requested_mode = self.requested_mode, None
                if req is not None:
                    if req != self.mode:
                        self.switch_mode(req)
                        last_id = 0
                    else:
                        self.push_status(force=True)
                self.apply_incident_mode()   # (v0.10) 카메라 화면이 안 와도 경보 모드는 바꾼다
                f = self.source.frames.wait_newer(last_id, 0.3)
                if f is not None:
                    last_id = f.id
                    self.process_frame(f)
                self.push_status()
                now = time.monotonic()
                self.capture_tick(now)
                if not self.dry and now - last_status_print >= self.args.status_every:
                    last_status_print = now
                    self._print_status()
                if t_end is not None and now >= t_end:
                    break
                if isinstance(self.source, FileSource) and self.source.finished.is_set():
                    break
        finally:
            self.close()

    def close(self):
        self.stop_event.set()
        if self.source is not None:
            self.source.stop(1.0)
        self.video.stop()
        self.sender.stop()
        log.info("종료: 처리 %d장, 위치 %d번, 사건 %d건, 영상 %d장, UGV 인식 %d장, 검은 테두리 사진 인식 %d장, 경보 태그 보고 %d건",
                 self.counts["frames"], self.counts["poses"], self.counts["incidents"], self.video.sent_frames,
                 self.counts["ugv"], self.counts["photo_seen"], self.counts["alerts"])


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="python -m bridge",
                                description="카메라 → 조원 위치 인식 → 중계 서버 연결 프로그램 (docs/api.md 7~12장)")
    p.add_argument("--settings", default=str(cfgmod.DEFAULT_SETTINGS), help="설정 파일 (기본 config/settings.toml)")
    p.add_argument("--server", help="서버 주소 (기본 [bridge] server_url), 예: http://127.0.0.1:8000")
    p.add_argument("--mode", choices=cfgmod.MODES, help="처음 모드 (기본 [bridge] default_mode). 서버가 vision_mode를 보내면 그걸 따른다")
    p.add_argument("--esp32-url", help="XIAO 영상 주소 (기본 [bridge] esp32_camera_url), 예: http://192.168.0.50:81/stream")
    p.add_argument("--synthetic", choices=("auto", "on", "off"), help="합성 카메라 (기본 [bridge] synthetic_camera)")
    p.add_argument("--synthetic-map", choices=("photos", "tags"), default="photos",
                   help="합성 카메라 지도 그림: photos = 태그+슬롯 사진(기본), tags = 태그만")
    p.add_argument("--truth", type=float, nargs="+", metavar="V",
                   help="서버 없이 합성 카메라 참값 고정: X Y [Z YAW] (m, 도)")
    p.add_argument("--tour", action="store_true",
                   help="서버 없이 합성 카메라: 이륙 지점 → (border 방식) [[demo_photos]] / (slot 방식) 슬롯 S1~S4 / "
                        "(tag 방식) 경보 태그 위 호버링 순회")
    p.add_argument("--tour-speed", type=float, default=0.3, help="--tour 이동 속도 m/s")
    p.add_argument("--tour-hover", type=float, default=4.0, help="--tour 슬롯 위에서 머무는 초")
    p.add_argument("--ugv", type=float, nargs="+", metavar="V",
                   help="합성 카메라에 UGV 태그 그리기: X Y [YAW] (m, 도). --truth와 같이 쓰면 드론 아래에 UGV를 둘 수 있다")
    p.add_argument("--ugv-circle", type=float, default=0.0, help="--ugv: (X, Y) 중심 이 반지름(m)으로 원 주행 (0 = 고정)")
    p.add_argument("--ugv-speed", type=float, default=0.1, help="--ugv-circle 주행 속도 m/s")
    p.add_argument("--input", help="오프라인 시험: 영상 파일 또는 사진 폴더")
    p.add_argument("--input-fps", type=float, help="--input 재생 속도 (기본 [video] send_fps)")
    p.add_argument("--input-once", action="store_true", help="--input을 한 번만 재생하고 끝냄")
    p.add_argument("--tt-upscale", type=int, default=1,
                   help="tt_down: 태그 찾기 전 화면 확대 배수 (2 = 작은 태그 인식률↑, 오차는 조금↑. README 참고)")
    p.add_argument("--tag-log", action=argparse.BooleanOptionalAction, default=None,
                   help="태그를 읽을 때마다 창에 번호·크기·위치 출력 (기본 [bridge] tag_log)")
    p.add_argument("--dry-run", action="store_true", help="서버에 아무것도 보내지 않고 보낼 내용을 출력")
    p.add_argument("--save-dir", help="잘라낸 사건 사진을 이 폴더에도 저장")
    p.add_argument("--record-dir", help="받은 카메라 원본 화면을 이 폴더에 PNG로 저장 (카메라 보정용)")
    p.add_argument("--record-every", type=float, default=1.0, help="--record-dir 저장 간격(초)")
    p.add_argument("--seconds", type=float, help="이 시간 뒤 자동 종료")
    p.add_argument("--seed", type=int, help="합성 카메라 잡음 시드")
    p.add_argument("--print-every", type=float, default=1.0, help="--dry-run 출력 간격(초)")
    p.add_argument("--status-every", type=float, default=5.0, help="상태 한 줄 출력 간격(초)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    log_path = add_log_file(args)
    s = cfgmod.load(args.settings)
    if args.server:
        import dataclasses
        s = dataclasses.replace(s, server_url=args.server.rstrip("/"))
    if args.truth and len(args.truth) not in (2, 3, 4):
        raise SystemExit("--truth는 X Y [Z YAW]")
    if args.ugv and len(args.ugv) not in (2, 3):
        raise SystemExit("--ugv는 X Y [YAW]")
    log.info("설정 %s, 서버 %s%s", s.source, s.server_url, " (dry-run: 보내지 않음)" if args.dry_run else "")
    if log_path:
        log.info("로그 파일: %s", log_path)
    bridge = Bridge(s, args)

    def stop(*_):
        log.info("종료 중… (Ctrl+C)")
        bridge.stop_event.set()
    signal.signal(signal.SIGINT, stop)
    bridge.run()
