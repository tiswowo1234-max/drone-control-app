"""(v0.11) 밝기 보정(docs/api.md 16.4)과 mode 4 태그 옆 고정 사진(16장).

- 상대 밝기·대비: 자동 노출로 검정이 회색(약 120)으로, 지도가 약 210~220으로 찍힌 화면 (합성 카메라 tone)
- 못 찾은 이유: 상태 줄 '사진 안 보임 — …', [사진 후보] 줄(초당 1번, 후보가 없으면 조용히)
- mode 4: 사진 자리 계산, 촬영 요청 expected → 테두리(crop_source border) / 태그 기준(crop_source tag) 자르기, 모드 전환
참값 부호: 합성 카메라는 실물 장착 각도(tt_mount_yaw_deg -90)로 그린다 (tests/test_border.py와 같은 방법).
"""
import base64
import dataclasses
import json
import logging
import math
import time

import cv2
import numpy as np
import pytest

from bridge import config, teammate
from bridge.border import BorderDetector, brightness_limits
from bridge.config import DemoPhoto
from bridge.localizers import make_localizer
from bridge.server_link import VideoLink
from bridge.slots import NoCapture
from bridge.sources import Frame
from bridge.synthetic import MapScene, SyntheticCamera, apply_tone, demo_picture
from bridge.tag_photo import crop_quad_m, draw_place, load_place, parse_expected, place_from_tag

WASH = (105.0, 250.0)        # 화면 밝기 0~255 → 105~250: 인쇄 검정 30 → 약 122, 지도 흰 바탕 → 약 215
PHOTO = DemoPhoto((0.468, 0.891), 0.0)


@pytest.fixture(scope="module")
def tag_map(settings):
    return json.loads(teammate.map_file("apriltag_map.json", settings.extra_tags).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def place(settings):
    p = load_place(teammate.map_file("apriltag_map.json", settings.extra_tags), 6, 0.0, settings.inspect)
    assert p is not None
    return p


@pytest.fixture(scope="module")
def place_scene(settings, place):
    return MapScene(settings.map_w_m, "photos", settings.extra_tags, (place.demo_photo(),), settings.inspect)


@pytest.fixture(scope="module")
def hidden_scene(settings, place):
    """테두리를 흰 종이처럼 그린 사진 (테두리 감지가 안 되는 경우 — 태그 기준 자르기 시험)."""
    return MapScene(settings.map_w_m, "photos", settings.extra_tags, (place.demo_photo(),), settings.inspect,
                    print_black=235)


@pytest.fixture(scope="module")
def photo_scene(settings):
    return MapScene(settings.map_w_m, "photos", settings.extra_tags, (PHOTO,), settings.inspect)


def _render(settings, scene, drone, seed=0, tone=None):
    x, y, z, yaw = drone
    w, h = settings.frame_size("tt_down")
    cam = SyntheticCamera(scene, w, h, settings.tt_hfov_deg, color=False, seed=seed, tone=tone)
    return cam.render(x, y, z, (yaw - settings.mount_yaw("tt_down")) % 360), cam


def _frames(settings, scene, drone, n, seed=0, dt=0.1, tone=None):
    t0 = time.monotonic()
    return [Frame(i + 1, _render(settings, scene, drone, seed + i, tone)[0], 1000.0 + i * dt, t0 + i * dt, drone, None)
            for i in range(n)]


def _cfg(settings, **kw):
    return dataclasses.replace(settings.inspect, **kw)


def _upright_score(crop, idx=0):
    """자른 사진이 시험 그림과 같은 방향이면 +, 180° 돌았으면 - (tests/test_border.py와 같음)."""
    pic = cv2.cvtColor(demo_picture(idx), cv2.COLOR_BGR2GRAY)
    g = crop if crop.ndim == 2 else cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)

    def ncc(a, b):
        a = cv2.resize(a, (b.shape[1], b.shape[0]), interpolation=cv2.INTER_AREA).astype(np.float32)
        b = b.astype(np.float32)
        a, b = a - a.mean(), b - b.mean()
        return float((a * b).sum() / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
    return ncc(g, pic) - ncc(g, cv2.rotate(pic, cv2.ROTATE_180))


# ---------------------------------------------------------------- 16.4 밝기 보정

def test_brightness_limits_rule(settings):
    c = _cfg(settings, max_border_gray=100, min_contrast=35, border_ratio_max=0.6, min_contrast_ratio=0.25)
    assert brightness_limits(c, 220) == pytest.approx((132, 35))     # 밝게 찍힌 화면: 검정 132까지
    assert brightness_limits(c, 100) == pytest.approx((100, 25))     # 어두운 화면: 대비 기준이 줄어든다
    old = _cfg(settings, max_border_gray=100, min_contrast=35, border_ratio_max=0.0, min_contrast_ratio=0.0)
    assert brightness_limits(old, 220) == (100, 35) and brightness_limits(old, 100) == (100, 35)   # 예전 절대값


def test_apply_tone():
    img = np.array([[0, 30, 235, 255]], np.uint8)
    out = apply_tone(img, WASH)
    assert out[0, 0] == 105 and out[0, 3] == 250 and 120 <= out[0, 1] <= 125
    assert apply_tone(img, None) is img


@pytest.mark.parametrize("z,yaw", [(0.5, 0.0), (0.5, 40.0), (0.3, 90.0), (0.3, 200.0)])
def test_relative_brightness_passes_where_absolute_failed(settings, photo_scene, z, yaw):
    drone = (PHOTO.center_m[0] + 0.02, PHOTO.center_m[1] - 0.01, z, yaw)
    img, cam = _render(settings, photo_scene, drone, seed=3, tone=WASH)
    old = BorderDetector(_cfg(settings, border_ratio_max=0.0, min_contrast_ratio=0.0, clahe=False))
    r = old.measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg, ref_height_m=z)
    assert not r.seen and r.status.startswith("테두리 밝기"), r.status
    assert r.plausible and 110 < r.border_gray < 135 and r.outside_gray > 190   # 이유와 잰 밝기
    new = BorderDetector(_cfg(settings, border_ratio_max=0.6, min_contrast_ratio=0.25, clahe=True))
    r = new.measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg, ref_height_m=z)
    assert r.seen and r.full_view, r.status
    assert r.border_gray > 100                                           # 절대 기준이었으면 떨어졌을 값
    assert r.height_m == pytest.approx(z, abs=0.03)


@pytest.mark.parametrize("tone", [None, WASH, (60.0, 255.0)])
def test_tags_and_map_still_rejected(settings, tag_map, tone):
    """상대 밝기·CLAHE로도 AprilTag(4cm 정사각형)·건물 윤곽은 사진이 아니다 (높이 기준 있음 / 태그 근접은 높이 기준 없이도)."""
    det = BorderDetector(_cfg(settings, border_ratio_max=0.6, min_contrast_ratio=0.25, clahe=True))
    scene = MapScene(settings.map_w_m, "tags", settings.extra_tags)
    for k, t in enumerate(tag_map["tags"][:10]):                       # 태그 바로 위 30cm
        img, cam = _render(settings, scene, (*t["center_xy_m"], 0.3, 20.0 + 37 * k), seed=k, tone=tone)
        r = det.measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg)
        assert not r.seen, r.line()
    rng = np.random.default_rng(5)
    for k in range(25):                                                # 지도 아무 데나
        x, y = rng.uniform(0.2, 2.3, 2)
        z = float(rng.choice([0.3, 0.5, 0.8]))
        img, cam = _render(settings, scene, (x, y, z, rng.uniform(0, 360)), seed=k, tone=tone)
        r = det.measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg, ref_height_m=z)
        assert not r.seen, (round(x, 2), round(y, 2), z, r.line())


def test_config_new_inspect_keys(settings, tmp_path):
    i = settings.inspect
    assert i.border_ratio_max == pytest.approx(0.6) and i.min_contrast_ratio == pytest.approx(0.25) and i.clahe is True
    assert settings.tag_photo.anchor_tag_id == 6 and settings.tag_photo.border_max_offset_cm > 0
    text = settings.source.read_text(encoding="utf-8")
    drop = ("border_ratio_max", "min_contrast_ratio", "clahe")
    p = tmp_path / "s.toml"
    p.write_text("\n".join(ln for ln in text.splitlines() if not ln.strip().startswith(drop)), encoding="utf-8")
    old = config.load(p).inspect
    assert (old.border_ratio_max, old.min_contrast_ratio, old.clahe) == (0.0, 0.0, False)   # 키가 없으면 예전 동작
    lines = [('method = "tag_photo"' if ln.strip().startswith("method") else ln) for ln in text.splitlines()]
    p.write_text("\n".join(lines), encoding="utf-8")
    s2 = config.load(p)
    assert s2.method == "tag_photo" and s2.border_inspect


# ---------------------------------------------------------------- 연결 프로그램 공통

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


def _bridge(settings, method="tag_photo", **inspect_kw):
    from bridge.app import Bridge, parse_args
    s = dataclasses.replace(settings, method=method, inspect=dataclasses.replace(settings.inspect, enabled=True, **inspect_kw))
    b = Bridge(s, parse_args(["--dry-run", "--synthetic", "off", "--mode", "tt_down"]))
    b.sender = FakeSender()
    b.video = FakeVideo()
    b.localizer = make_localizer("tt_down", s)
    return b


def _expected(place, shift=(0.0, 0.0)):
    """서버 photo_capture의 expected (명세 16.3, m)."""
    d = np.asarray(shift, float)
    return {"center_m": [place.center_m[0] + d[0], place.center_m[1] + d[1]],
            "corners_m": (np.asarray(place.corners_m) + d).tolist(), "axis_deg": place.axis_deg}


def _decode(p):
    return cv2.imdecode(np.frombuffer(base64.b64decode(p["photo_jpeg_b64"]), np.uint8), cv2.IMREAD_UNCHANGED)


# ---------------------------------------------------------------- 못 찾은 이유

def test_reject_reason_status_and_candidate_log(settings, photo_scene, caplog):
    b = _bridge(settings, method="border", border_ratio_max=0.0, min_contrast_ratio=0.0, clahe=False)
    drone = (PHOTO.center_m[0] + 0.02, PHOTO.center_m[1], 0.5, 0.0)
    with caplog.at_level(logging.INFO, logger="bridge"):
        for f in _frames(settings, photo_scene, drone, 6, tone=WASH):   # 0.5초 동안 6장
            b.process_frame(f)
    assert not b.sender.photo_rel
    st = b.photo_status_text()
    assert st.startswith("사진 안 보임 — 테두리 밝기 ") and "> 100" in st, st
    cand = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[사진 후보]")]
    assert len(cand) == 1, cand                                        # 초당 1번까지
    assert "테두리 밝기" in cand[0] and "바깥 " in cand[0] and "짧은 변" in cand[0]


def test_reject_reason_quiet_without_candidates(settings, photo_scene, caplog):
    b = _bridge(settings, method="border")
    with caplog.at_level(logging.INFO, logger="bridge"):
        for f in _frames(settings, photo_scene, (2.0, 0.4, 0.5, 0.0), 3):   # 사진 없는 곳
            b.process_frame(f)
    assert not any(r.getMessage().startswith("[사진 후보]") for r in caplog.records)
    assert b.photo_status_text().startswith("사진 안 보임")
    if b.border_last.n_candidates == 0:
        assert b.photo_status_text().startswith("사진 안 보임 (")       # 후보가 없으면 이유도 없음


# ---------------------------------------------------------------- mode 4 사진 자리

def test_place_matches_spec(settings, tag_map, place):
    t = next(t for t in tag_map["tags"] if t["id"] == 6)
    c = np.asarray(t["corners_xy_m"])
    u = (c[0] + c[1]) / 2 - (c[2] + c[3]) / 2
    u /= np.linalg.norm(u)
    want = np.asarray(t["center_xy_m"]) + u * (tag_map["paper_size_m"] / 2 + 0.115)
    assert place.center_m == pytest.approx(tuple(want), abs=1e-9)
    assert place.axis_deg == pytest.approx(360 - 32.4, abs=0.5)        # 6번 태그는 반시계 약 32°
    k = np.asarray(place.corners_m)
    assert np.linalg.norm(k[1] - k[0]) == pytest.approx(0.17) and np.linalg.norm(k[2] - k[1]) == pytest.approx(0.23)
    far = (k[0] + k[1]) / 2 - np.asarray(place.center_m)
    assert far @ u == pytest.approx(0.115)                             # TL·TR = 태그에서 먼 쪽
    v = k[1] - k[0]
    assert v[0] * u[1] - v[1] * u[0] > 0                               # TL → TR은 위에서 볼 때 오른쪽(위쪽 u에서 시계 90°)
    gap = place_from_tag(t, tag_map["paper_size_m"], 0.02, settings.inspect)
    assert np.asarray(gap.center_m) - np.asarray(place.center_m) == pytest.approx(u * 0.02)
    inner = crop_quad_m(place, settings.inspect)
    assert np.linalg.norm(inner[1] - inner[0]) == pytest.approx(0.13) and np.linalg.norm(inner[2] - inner[1]) == pytest.approx(0.19)
    e = parse_expected(_expected(place))
    assert e.source == "server" and e.center_m == pytest.approx(place.center_m) and e.axis_deg == pytest.approx(place.axis_deg)
    no_axis = _expected(place)
    del no_axis["axis_deg"]
    assert parse_expected(no_axis).axis_deg == pytest.approx(place.axis_deg)
    assert parse_expected({"center_m": [1, 2]}) is None and parse_expected(None) is None
    assert parse_expected({"center_m": [1, "x"], "corners_m": [[0, 0]] * 4}) is None


def test_mode_switch_to_tag_photo(settings, place_scene, place):
    b = _bridge(settings, method="tag")
    b.request_capture("cap-0", _expected(place))
    assert b._capture_req is None                                      # tag 모드: 무시
    b.request_incident_mode("tag_photo", [0, 4, 16, 19])
    b.apply_incident_mode()
    assert b.incident_mode == "tag_photo" and isinstance(b.capture, NoCapture)
    assert b.video.statuses[-1]["incident_mode"] == "tag_photo"
    drone = (place.center_m[0] + 0.02, place.center_m[1], 0.3, place.axis_deg)
    for f in _frames(settings, place_scene, drone, 3):
        b.process_frame(f)
    assert b.sender.photo_rel, "mode 4도 테두리를 찾아 photo_rel을 보낸다"
    assert b.view_last is not None                                     # 앱 영상에 사진 자리 그리기용 자세
    b.request_capture("cap-1", _expected(place))
    assert b._capture_req.id == "cap-1" and b._capture_req.mode == "tag_photo"
    b.request_incident_mode("border")
    b.apply_incident_mode()
    assert b._capture_req is None                                      # 요청을 받은 모드를 떠나면 버린다


def test_video_link_capture_expected(settings, place):
    got = []
    v = VideoLink(settings.server_url, lambda m: None, lambda: {}, dry_run=True,
                  on_capture=lambda *a: got.append(a))
    v._on_text(json.dumps({"type": "photo_capture", "id": "cap-3"}))
    v._on_text(json.dumps({"type": "photo_capture", "id": "cap-4", "expected": _expected(place)}))
    assert got[0] == ("cap-3",) and got[1][0] == "cap-4" and got[1][1]["axis_deg"] == pytest.approx(place.axis_deg)


# ---------------------------------------------------------------- mode 4 촬영

@pytest.mark.parametrize("yaw_off", [0.0, 180.0])
def test_mode4_capture_with_border(settings, place_scene, place, yaw_off):
    b = _bridge(settings)
    drone = (place.center_m[0] + 0.01, place.center_m[1] - 0.01, 0.3, (place.axis_deg + yaw_off) % 360)
    frames = _frames(settings, place_scene, drone, 4, seed=20)
    b.process_frame(frames[0])
    b.request_capture("cap-7", _expected(place))
    for f in frames[1:]:
        b.process_frame(f)
    assert len(b.sender.incidents) == 1
    p = b.sender.incidents[0]
    assert p["method"] == "tag_photo" and p["crop_source"] == "border" and p["capture_id"] == "cap-7"
    assert p["slot"] is None and p["place"] is None and p["detection"] is None and p["mode"] == "tt_down"
    assert math.hypot(p["x_m"] - place.center_m[0], p["y_m"] - place.center_m[1]) < 0.03
    assert "drone" in p and isinstance(p["ts"], float)
    img = _decode(p)
    assert img.shape[1] == settings.crop_width_px and img.shape[0] > img.shape[1]
    assert _upright_score(img) > 0.2                                   # 위쪽 = 태그에서 먼 쪽 (드론 방향과 무관)
    assert b._capture_req is None


def _old_capture(settings):
    """예전 촬영 규칙(첫 장 바로 보냄, capture_wait_s 절반 뒤 태그 기준)으로 고정 — 2026-12-05 설정값과 무관하게 같은 동작을 시험."""
    return dataclasses.replace(settings, tag_photo=dataclasses.replace(settings.tag_photo, tag_fallback_after_frac=0.5))


def test_mode4_tag_fallback_when_border_hidden(settings, hidden_scene, place):
    settings = _old_capture(settings)
    b = _bridge(settings, capture_stable_count=1)
    drone = (place.center_m[0] - 0.01, place.center_m[1] + 0.01, 0.3, place.axis_deg)
    frames = _frames(settings, hidden_scene, drone, 4, seed=30)
    b.request_capture("cap-8", _expected(place))
    for f in frames[:2]:
        b.process_frame(f)
    assert b.border_last is not None and not b.border_last.seen
    assert not b.sender.incidents                                      # capture_wait_s의 절반 전에는 테두리를 기다림
    req = b._capture_req
    assert req is not None and req.fallback is not None and req.why_border.startswith("안 보임")
    b.capture_tick(time.monotonic() + settings.inspect.capture_wait_s + 1)   # 마감 → 태그 기준 후보를 보냄
    assert len(b.sender.incidents) == 1 and b._capture_req is None
    p = b.sender.incidents[0]
    assert p["method"] == "tag_photo" and p["crop_source"] == "tag" and p["capture_id"] == "cap-8"
    assert (p["x_m"], p["y_m"]) == pytest.approx(place.center_m, abs=1e-4)   # 사진 자리 중심
    assert "drone" in p
    img = _decode(p)
    W = settings.crop_width_px
    assert img.shape[:2] == (round(W * 19 / 13), W)                    # 안쪽 13×19 세로 사진
    assert _upright_score(img) > 0.3                                   # 위쪽 = 태그에서 먼 쪽 = 시험 그림 위쪽
    # 절반이 지난 뒤면 마감을 기다리지 않고 바로 보낸다
    b.request_capture("cap-9", _expected(place))
    b._capture_req.started -= settings.inspect.capture_wait_s * 0.6
    b.process_frame(frames[2])
    assert len(b.sender.incidents) == 2 and b.sender.incidents[1]["crop_source"] == "tag"
    assert b.sender.incidents[1]["capture_id"] == "cap-9"


def test_mode4_border_far_from_expected_uses_tag(settings, place_scene, place):
    settings = _old_capture(settings)
    b = _bridge(settings, capture_stable_count=1)
    drone = (place.center_m[0], place.center_m[1], 0.3, place.axis_deg)
    b.request_capture("cap-5", _expected(place, shift=(0.0, 0.03)))  # expected가 3cm 어긋남: 허용 범위(8cm) 안 → 테두리
    b.process_frame(_frames(settings, place_scene, drone, 1, seed=40)[0])
    assert len(b.sender.incidents) == 1 and b.sender.incidents[0]["crop_source"] == "border"
    a = math.radians(place.axis_deg)
    b.request_capture("cap-6", _expected(place, shift=(0.10 * math.sin(a), 0.10 * math.cos(a))))   # 10cm 어긋남 (> 8cm)
    for f in _frames(settings, place_scene, drone, 2, seed=41):
        b.process_frame(f)
    req = b._capture_req
    assert req is not None and "떨어짐" in req.why_border
    b.capture_tick(time.monotonic() + 10)
    assert len(b.sender.incidents) == 2 and b.sender.incidents[1]["crop_source"] == "tag"


def test_mode4_nothing_usable_sends_nothing(settings, place_scene, place, caplog):
    b = _bridge(settings)
    b.request_capture("cap-2", _expected(place))
    for f in _frames(settings, place_scene, (0.5, 0.5, 0.3, 0.0), 2):  # 사진 자리가 화면 밖
        b.process_frame(f)
    with caplog.at_level(logging.WARNING, logger="bridge"):
        b.capture_tick(time.monotonic() + 10)
    assert not b.sender.incidents and b._capture_req is None
    msg = " ".join(r.getMessage() for r in caplog.records)
    assert "cap-2" in msg and "태그 기준" in msg


def test_mode4_without_expected_uses_tag_map(settings, place_scene, place):
    b = _bridge(settings)
    assert b.tag_place is not None and b.tag_place.center_m == pytest.approx(place.center_m)
    b.request_capture("cap-1")                                         # expected 없음 → 태그 지도로 계산한 자리
    assert b._capture_req.place is b.tag_place
    b.request_capture("cap-1b", {"bogus": 1})                          # 형식이 틀려도 같음
    assert b._capture_req.place is b.tag_place


def test_mode4_overlay_and_synthetic_scene(settings, place_scene, place):
    b = _bridge(settings)
    f = _frames(settings, place_scene, (*place.center_m, 0.3, place.axis_deg), 1)[0]
    b.process_frame(f)
    ov = draw_place(f.image, b.view_last[1], place)
    assert ov.ndim == 3 and np.any((ov[..., 0].astype(int) - ov[..., 1].astype(int)) > 150)   # 자홍색 선
    assert draw_place(f.image, None, place).ndim == 3
    # 연결 프로그램의 합성 카메라 지도에 mode 4 사진이 들어간다 ([[demo_photos]] + 태그 옆 사진)
    from bridge.app import Bridge, parse_args
    s = dataclasses.replace(settings, method="tag_photo")
    b2 = Bridge(s, parse_args(["--dry-run", "--synthetic", "on", "--truth", "1.53", "1.87", "0.3", "--mode", "tt_down",
                               "--synthetic-tone", "100", "245"]))
    src = b2._make_source("tt_down")
    assert any(ph.center_m == pytest.approx(place.center_m) for ph in b2.scene.photos)
    assert len(b2.scene.photos) == len(settings.demo_photos) + 1
    assert src.camera.tone == (100.0, 245.0)                           # --synthetic-tone


# ---------------------------------------------------------------- (2026-12-05) '확실히 인식'해야 보냄

def test_capture_waits_for_stable_border(settings, place_scene, place):
    """테두리가 다 보이는 인식이 capture_stable_count(3)번 모여야 보낸다 (실물: 인식이 끊겼다 이어짐)."""
    b = _bridge(settings, capture_stable_count=3, capture_stable_window_s=10.0, capture_stable_cm=4.0)
    drone = (place.center_m[0] + 0.01, place.center_m[1] - 0.01, 0.5, place.axis_deg)   # 비행 고도 50cm
    frames = _frames(settings, place_scene, drone, 4, seed=60)
    b.request_capture("cap-21", _expected(place))
    b.process_frame(frames[0])
    b.process_frame(frames[1])
    assert not b.sender.incidents and "확실하지 않음" in b._capture_req.why_border
    b.process_frame(frames[2])
    assert len(b.sender.incidents) == 1 and b.sender.incidents[0]["crop_source"] == "border"


def test_stable_rule_ignores_scattered_positions(settings):
    from bridge.app import CaptureReq
    b = _bridge(settings, capture_stable_count=3, capture_stable_window_s=2.0, capture_stable_cm=4.0)
    req = CaptureReq("cap-x", time.monotonic() + 5, "border")
    pos = lambda f, r: type("B", (), {"forward_m": f, "right_m": r})()
    assert b.border_stable(req, pos(0.00, 0.00), 0.0)[0] is False
    assert b.border_stable(req, pos(0.10, 0.00), 0.5)[0] is False          # 10cm 떨어짐 → 같은 자리로 안 셈
    assert b.border_stable(req, pos(0.01, 0.01), 1.0)[0] is False          # 같은 자리 2번
    assert b.border_stable(req, pos(0.00, 0.02), 1.5)[0] is True           # 같은 자리 3번 → 확실
    req2 = CaptureReq("cap-y", time.monotonic() + 5, "border")
    b.border_stable(req2, pos(0.0, 0.0), 0.0)
    b.border_stable(req2, pos(0.0, 0.0), 1.0)
    assert b.border_stable(req2, pos(0.0, 0.0), 5.0)[0] is False           # 창(2초)을 벗어난 오래된 인식은 안 셈


def test_settings_capture_rule():
    s = config.load(config.DEFAULT_SETTINGS)
    assert s.inspect.capture_stable_count == 3 and s.inspect.capture_wait_s == 6.0
    assert s.tag_photo.tag_fallback_after_frac == 1.0
