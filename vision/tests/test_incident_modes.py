"""(v0.10) 사건 경보 모드 3가지 (docs/api.md 15장): 서버 incident_mode 메시지 → 장 경계에서 전환,
모드별 보고(border = 검은 테두리 사진, slot = 슬롯 촬영, tag = 경보 태그), 경보 태그 보고 형식·쉬는 시간.

참값 부호: 합성 카메라는 실물 장착 각도(tt_mount_yaw_deg -90)로 그린다 (tests/test_border.py와 같은 방법).
"""
import base64
import dataclasses
import json
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from bridge import config, teammate
from bridge.alert_tags import TagAlert, draw_overlay, load_tag_centers, overlay_text
from bridge.config import DemoPhoto, parse_alert_tag_ids
from bridge.localizers import PoseResult, make_localizer
from bridge.server_link import VideoLink
from bridge.slots import NoCapture, SlotCapture
from bridge.sources import Frame
from bridge.synthetic import MapScene, SyntheticCamera

ALERT = (0, 4, 16, 19)


@pytest.fixture(scope="module")
def centers(settings):
    return load_tag_centers(teammate.map_file("apriltag_map.json", settings.extra_tags))


@pytest.fixture(scope="module")
def photo_scene(settings):
    return MapScene(settings.map_w_m, "photos", settings.extra_tags, (DemoPhoto((0.468, 0.891), 0.0),), settings.inspect)


class FakeSender:
    def __init__(self):
        self.photo_rel, self.incidents = [], []

    def send_photo_rel(self, p):
        self.photo_rel.append(p)

    def send_incident(self, p):
        self.incidents.append(p)

    def send_pose(self, p):
        pass

    def send_ugv(self, p):
        pass

    def send_ugv_rel(self, p):
        pass

    def start(self):
        pass

    def stop(self):
        pass


class FakeVideo:
    def __init__(self):
        self.statuses = []
        self.sent_frames = 0

    def send_status(self, st):
        self.statuses.append(st)
        return True

    def start(self):
        pass

    def stop(self):
        pass


def _bridge(settings, method="border", **kw):
    from bridge.app import Bridge, parse_args
    s = dataclasses.replace(settings, method=method, alert_tag_ids=ALERT,
                            inspect=dataclasses.replace(settings.inspect, enabled=True), **kw)
    b = Bridge(s, parse_args(["--dry-run", "--synthetic", "off", "--mode", "tt_down"]))
    b.sender = FakeSender()
    b.video = FakeVideo()
    b.localizer = make_localizer("tt_down", s)
    return b


def _render(settings, scene, drone, mode="tt_down", seed=0):
    """drone = (x, y, z, 드론 앞쪽 yaw). 실물과 같은 장착 각도로 그린다."""
    x, y, z, yaw = drone
    w, h = settings.frame_size(mode)
    hfov = settings.tt_hfov_deg if mode == "tt_down" else (settings.esp32_hfov_deg or 68.0)
    cam = SyntheticCamera(scene, w, h, hfov, color=(mode == "esp32"), seed=seed)
    return cam.render(x, y, z, (yaw - settings.mount_yaw(mode)) % 360)


def _frames(settings, scene, drone, n, seed=0, dt=0.1, mode="tt_down"):
    t0 = time.monotonic()
    return [Frame(i + 1, _render(settings, scene, drone, mode, seed + i), 1000.0 + i * dt, t0 + i * dt, drone, None)
            for i in range(n)]


# ---------------------------------------------------------------- 설정·메시지

def test_config_alert_tag_ids_and_tag_method(settings, tmp_path):
    assert settings.alert_tag_ids == ALERT                         # config/settings.toml [incident] alert_tag_ids
    text = settings.source.read_text(encoding="utf-8")

    def load_with(method_line=None, alert_line=None):
        out = []
        for ln in text.splitlines():
            st = ln.strip()
            if st.startswith("method") and method_line is not None:
                ln = method_line
            elif st.startswith("alert_tag_ids") and alert_line is not None:
                ln = alert_line
            out.append(ln)
        p = tmp_path / "s.toml"
        p.write_text("\n".join(out), encoding="utf-8")
        return config.load(p)

    assert load_with('method = "tag"').method == "tag"
    assert load_with('method = "slot"').method == "slot"
    with pytest.raises(ValueError):
        load_with('method = "bogus"')
    assert load_with(alert_line="").alert_tag_ids == config.DEFAULT_ALERT_TAG_IDS   # 키가 없으면 기본값
    assert load_with(alert_line="alert_tag_ids = [7, 7, 3]").alert_tag_ids == (7, 3)
    with pytest.raises(ValueError):
        load_with(alert_line='alert_tag_ids = ["a"]')
    assert parse_alert_tag_ids([1, 2]) == (1, 2)
    assert parse_alert_tag_ids([True]) is None and parse_alert_tag_ids([-1]) is None and parse_alert_tag_ids(3) is None


def test_video_link_incident_mode_message(settings):
    got = []
    v = VideoLink(settings.server_url, lambda m: None, lambda: {}, dry_run=True,
                  on_incident_mode=lambda m, ids: got.append((m, ids)))
    v._on_text(json.dumps({"type": "incident_mode", "mode": "tag", "alert_tag_ids": [0, 4, 16, 19]}))
    v._on_text(json.dumps({"type": "incident_mode", "mode": "slot"}))
    assert got == [("tag", [0, 4, 16, 19]), ("slot", None)]
    VideoLink(settings.server_url, lambda m: None, lambda: {}, dry_run=True)._on_text(
        json.dumps({"type": "incident_mode", "mode": "tag"}))      # 콜백 없으면 무시


def test_switch_all_three_modes(settings):
    b = _bridge(settings, method="border")
    assert b.incident_mode == "border" and isinstance(b.capture, NoCapture)   # 메시지 전: [incident] method
    assert b.status_dict()["incident_mode"] == "border"
    b.request_incident_mode("slot", [0, 4, 16, 19])
    assert b.incident_mode == "border"                             # 장 경계에서만 바뀐다
    b.apply_incident_mode()
    assert b.incident_mode == "slot" and isinstance(b.capture, SlotCapture)
    assert b.video.statuses[-1]["incident_mode"] == "slot"         # bridge_status로 알림
    b.request_incident_mode("tag", [1, 2])
    b.apply_incident_mode()
    assert b.incident_mode == "tag" and isinstance(b.capture, NoCapture)
    assert b.alert_tag_ids == (1, 2) and b.tag_alert.ids == (1, 2)
    b.request_incident_mode("border")                              # alert_tag_ids 없으면 지금 목록 유지
    b.apply_incident_mode()
    assert b.incident_mode == "border" and b.alert_tag_ids == (1, 2)
    b.request_incident_mode("bogus", [0])                          # 모르는 모드 → 무시
    b.request_incident_mode("photo_finder", [0])                   # 서버가 고를 수 있는 모드가 아님
    b.apply_incident_mode()
    assert b.incident_mode == "border"
    b.request_incident_mode("tag", ["x"])                          # 이상한 목록 → 지금 목록 유지
    b.apply_incident_mode()
    assert b.incident_mode == "tag" and b.alert_tag_ids == (1, 2)


def test_same_mode_resent_keeps_cooldown_new_ids_reset(settings):
    b = _bridge(settings, method="tag")
    b.tag_alert.last_sent[16] = 5.0
    b.request_incident_mode("tag", list(ALERT))                    # 다시 연결할 때마다 같은 값이 온다
    b.apply_incident_mode()
    assert b.tag_alert.last_sent == {16: 5.0}
    b.request_incident_mode("tag", [16, 19])                       # 목록이 바뀌면 기록을 비운다
    b.apply_incident_mode()
    assert b.tag_alert.last_sent == {}


def test_photo_capture_ignored_outside_border(settings):
    b = _bridge(settings, method="tag")
    b.request_capture("cap-1")
    assert b._capture_req is None                                  # tag 모드: 무시 (로그만)
    b.request_incident_mode("border")
    b.request_capture("cap-2")                                     # 전환 요청이 아직 적용 전이어도 border면 받는다
    assert b._capture_req[0] == "cap-2"
    b.apply_incident_mode()
    assert b._capture_req[0] == "cap-2"                            # border로 바꿀 때는 지우지 않는다
    b.request_incident_mode("slot")
    b.apply_incident_mode()
    assert b._capture_req is None                                  # border를 떠나면 버린다


# ---------------------------------------------------------------- 모드별 보고

def test_border_only_in_border_mode(settings, photo_scene):
    drone = (0.468 + 0.02, 0.891, 0.5, 0.0)
    for method, want in (("tag", False), ("slot", False), ("border", True)):
        b = _bridge(settings, method=method)
        for f in _frames(settings, photo_scene, drone, 3):
            b.process_frame(f)
        assert bool(b.sender.photo_rel) is want, method
        assert (b.border_last is not None) is want, method


def test_slot_capture_only_in_slot_mode(settings, scene):
    s4 = next(sl for sl in settings.slots if sl.slot == 4)
    drone = (*s4.center_m, 0.5, 0.0)
    frames = _frames(settings, scene, drone, int(settings.still_s / 0.1) + 10)
    results = {}
    for method in ("slot", "border", "tag"):
        # 슬롯 조건 자체는 tests/test_slots.py가 본다. 여기서는 모드에 따라 켜지는지만 (합성 화면 위치 흔들림 허용)
        b = _bridge(settings, method=method, photo_search_period_s=0.0, still_cm=30.0)
        for f in frames:
            b.process_frame(f)
        results[method] = [i for i in b.sender.incidents if i["method"] == "slot"]
    assert len(results["slot"]) == 1 and results["slot"][0]["slot"] == 4
    assert results["border"] == [] and results["tag"] == []


# ---------------------------------------------------------------- mode 3 경보 태그

def test_tag_alert_cooldown_unit(centers):
    ta = TagAlert(centers, ALERT, cooldown_s=30.0)
    tags = [SimpleNamespace(id=16, corners=np.zeros((4, 2))), SimpleNamespace(id=5, corners=np.zeros((4, 2)))]
    found = ta.frame_tags(None, tags)
    seen = ta.seen(found, 0.0)
    assert seen.ids == [16]                                        # 경보 태그만
    assert ta.due(seen, 0.0) == [16]
    assert ta.due(ta.seen(found, 1.0), 1.0) == []                  # 쉬는 중
    assert ta.due(ta.seen(found, 30.5), 30.5) == [16]              # report_cooldown_s 뒤 다시
    ta.reset()
    assert ta.due(ta.seen(found, 31.0), 31.0) == [16]              # 모드 전환 뒤에는 바로
    assert ta.center(16) == pytest.approx(centers[16])
    assert ta.due(ta.seen([(5, np.zeros((4, 2)))], 100.0), 100.0) == []


def test_bridge_tag_alert_payload(settings, scene, centers):
    b = _bridge(settings, method="tag")
    tid = 19
    drone = (centers[tid][0] + 0.03, centers[tid][1] - 0.02, 0.5, 0.0)
    for f in _frames(settings, scene, drone, 5):
        b.process_frame(f)
    alerts = [i for i in b.sender.incidents if i["method"] == "tag"]
    assert len(alerts) == 1                                        # 같은 태그는 쉬는 시간에 한 번
    p = alerts[0]
    assert p["tag_id"] == tid and p["mode"] == "tt_down" and p["slot"] is None and p["detection"] is None
    assert (p["x_m"], p["y_m"]) == pytest.approx(centers[tid], abs=1e-4)   # 태그의 지도 위치
    assert "lat" in p and "lon" in p and isinstance(p["ts"], float)
    assert "drone" in p and abs(p["drone"]["x_m"] - drone[0]) < 0.05
    jpg = base64.b64decode(p["photo_jpeg_b64"])
    assert len(jpg) <= settings.max_photo_kb * 1024
    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_UNCHANGED)
    w, h = settings.frame_size("tt_down")
    # 앱 영상과 같은 방향 (앞쪽 위: TT 하단 -90° → 세로 화면), 크기는 줄이지 않는다
    assert img.shape[:2] == ((w, h) if settings.video_forward_up else (h, w))
    assert b.alert_last is not None and tid in b.alert_last.ids
    assert b.counts["alerts"] == 1


def test_mode_switch_resets_alerted_tags(settings, scene, centers):
    b = _bridge(settings, method="tag")
    frames = _frames(settings, scene, (*centers[19], 0.5, 0.0), 4)
    b.process_frame(frames[0])
    assert [i["tag_id"] for i in b.sender.incidents] == [19]
    b.request_incident_mode("border")
    b.process_frame(frames[1])                                     # border: 경보 태그 보고 안 함
    b.request_incident_mode("tag")
    b.process_frame(frames[2])                                     # 다시 tag: 기록이 비어 바로 보고
    b.process_frame(frames[3])
    assert [i["tag_id"] for i in b.sender.incidents] == [19, 19]


def test_non_alert_tags_ignored(settings, scene, centers):
    b = _bridge(settings, method="tag")
    others = [i for i in centers if i not in ALERT]
    # 경보 태그에서 50cm 넘게 떨어진 일반 태그 위 (화면에 경보 태그가 안 들어오게)
    tid = next(i for i in others
               if min(np.hypot(centers[i][0] - centers[a][0], centers[i][1] - centers[a][1]) for a in ALERT) > 0.6)
    frames = _frames(settings, scene, (*centers[tid], 0.5, 0.0), 3)
    for f in frames:
        b.process_frame(f)
    assert b.last_result.tags, "태그는 보여야 함"
    assert b.sender.incidents == [] and b.alert_last is None


def test_alert_tag_outside_localization_roi(settings, scene, centers):
    """위치 계산은 가운데 영역(tt_tag_roi) 태그만 쓰지만, 경보는 화면 전체에서 찾는다."""
    assert settings.tt_tag_roi < 1.0
    tid = 19
    hit = None
    for dx, dy in ((0.30, 0), (0, 0.30), (0, -0.30), (0, 0.22), (0, -0.22), (0.22, 0), (0.26, 0), (0, 0.26)):
        b = _bridge(settings, method="tag")
        f = _frames(settings, scene, (centers[tid][0] + dx, centers[tid][1] + dy, 0.5, 0.0), 1)[0]
        b.process_frame(f)
        if tid in (b.last_result.tag_ignored or []):
            hit = b
            break
    assert hit is not None, "경보 태그가 가운데 영역 밖에 보이는 위치를 찾지 못함"
    assert [i["tag_id"] for i in hit.sender.incidents] == [tid]


def test_esp32_detects_tags_from_image(settings, centers):
    color_scene = MapScene(settings.map_w_m, "photos", settings.extra_tags)
    b = _bridge(settings, method="tag")
    b.mode = "esp32"
    tid = 19
    f = _frames(settings, color_scene, (*centers[tid], 0.5, 0.0), 1, mode="esp32")[0]
    assert f.image.ndim == 3
    assert tid in [i for i, _ in b.tag_alert.frame_tags(f.image, None)]   # esp32는 위치 계산이 태그 목록을 안 준다
    b.process_tag_alert(f, PoseResult(False, tags=None))
    assert len(b.sender.incidents) == 1
    p = b.sender.incidents[0]
    assert p["mode"] == "esp32" and p["tag_id"] == tid and "drone" not in p   # 드론 위치 모르면 drone 없음


def test_alert_overlay(settings, scene, centers):
    b = _bridge(settings, method="tag")
    f = _frames(settings, scene, (*centers[19], 0.5, 0.0), 1)[0]
    b.process_frame(f)
    ov = draw_overlay(f.image, b.alert_last)
    assert ov.ndim == 3 and np.any((ov[..., 2].astype(int) - ov[..., 1].astype(int)) > 150)   # 빨간 사각형
    assert overlay_text(ov, b.alert_last, row=1).shape == ov.shape
    assert overlay_text(f.image, None).ndim == 3
