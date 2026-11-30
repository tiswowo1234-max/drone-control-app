"""(v0.9) 검은 테두리 사진 확인 (docs/api.md 14장): 합성 카메라에 바깥 17×23cm 사진을 그려 넣고
드론 기준 위치·높이·긴 변 방향, 지도 위치, 자르기 방향, 촬영 요청 처리를 확인한다.

참값 부호: 합성 카메라(geometry.look_down)는 실물로 확인한 장착 각도(tt_mount_yaw_deg -90)로 그린다 →
'드론 앞쪽'·'오른쪽'·'시계 +'가 실물과 같은 뜻이다 (tests/test_ugv.py와 같은 방법).
"""
import base64
import dataclasses
import json
import math
import time

import cv2
import numpy as np
import pytest

from bridge import config
from bridge.border import BorderDetector, plus_y_is_up, rectify, wrap90
from bridge.config import DemoPhoto
from bridge.geometry import pinhole_K
from bridge.localizers import make_localizer
from bridge.server_link import HttpSender, VideoLink
from bridge.slots import NoCapture, SlotCapture, make_capture
from bridge.sources import Frame
from bridge.synthetic import MapScene, SyntheticCamera, demo_picture

# 시험용 사진 배치 (settings.toml [[demo_photos]]와 따로 둔다 — 설정을 바꿔도 시험은 그대로)
PHOTOS = (DemoPhoto((0.468, 0.891), 0.0),      # 예전 S4 자리 (건물 위), 위쪽 = 지도 위쪽
          DemoPhoto((1.122, 2.207), 30.0),     # 예전 S2 자리
          DemoPhoto((1.300, 0.820), 150.0))    # 길 가 (태그 2개 근처), 사진 위쪽이 지도 아래쪽에 가까움


@pytest.fixture(scope="module")
def photo_scene(settings):
    return MapScene(settings.map_w_m, "photos", settings.extra_tags, PHOTOS, settings.inspect)


def _cam(settings, scene, mode="tt_down", seed=0):
    w, h = settings.frame_size(mode)
    hfov = settings.tt_hfov_deg if mode == "tt_down" else (settings.esp32_hfov_deg or 68.0)
    return SyntheticCamera(scene, w, h, hfov, color=(mode == "esp32"), seed=seed)


def _render(settings, scene, drone, mode="tt_down", seed=0):
    """drone = (x, y, z, 드론 앞쪽 yaw). 실물과 같은 장착 각도로 그린다."""
    x, y, z, yaw = drone
    cam = _cam(settings, scene, mode, seed)
    return cam.render(x, y, z, (yaw - settings.mount_yaw(mode)) % 360), cam


def _expected(drone, photo: DemoPhoto):
    """참값: 드론 기준 (앞, 오른쪽), 높이, 긴 변 상대 방향 (-90, 90]."""
    x, y, z, yaw = drone
    dx, dy = photo.center_m[0] - x, photo.center_m[1] - y
    a = math.radians(yaw)
    return (dx * math.sin(a) + dy * math.cos(a), dx * math.cos(a) - dy * math.sin(a), z,
            wrap90(photo.long_axis_deg - yaw))


def test_wrap90():
    assert wrap90(0) == 0 and wrap90(90) == 90 and wrap90(-90) == 90 and wrap90(180) == 0
    assert wrap90(100) == pytest.approx(-80) and wrap90(-100) == pytest.approx(80) and wrap90(270) == 90


CASES = [  # (사진 번호, 높이, 드론 앞쪽 yaw, 사진 중심 기준 드론 위치 (dx, dy) m)
    (0, 0.50, 0.0, (0.0, 0.0)),
    (0, 0.50, 37.0, (0.05, -0.04)),
    (1, 0.50, 200.0, (-0.06, 0.03)),
    (2, 0.50, 300.0, (0.04, 0.06)),
    (0, 0.30, 90.0, (0.0, 0.0)),
    (1, 0.30, 15.0, (0.02, -0.02)),
    (2, 0.30, 140.0, (-0.03, 0.01)),
    (2, 0.30, 330.0, (0.01, 0.03)),
]


@pytest.mark.parametrize("mode", ["tt_down", "esp32"])
@pytest.mark.parametrize("idx,z,yaw,off", CASES)
def test_relative_pose(settings, photo_scene, mode, idx, z, yaw, off):
    ph = PHOTOS[idx]
    drone = (ph.center_m[0] + off[0], ph.center_m[1] + off[1], z, yaw)
    img, cam = _render(settings, photo_scene, drone, mode, seed=idx * 10 + int(z * 100))
    det = BorderDetector(settings.inspect)
    r = det.measure(img, 0.0, cam.K, np.zeros(5), settings.mount_yaw(mode), ref_height_m=z)
    assert r.seen, r.status
    fwd, rgt, h, rel = _expected(drone, ph)
    assert r.forward_m == pytest.approx(fwd, abs=0.02)
    assert r.right_m == pytest.approx(rgt, abs=0.02)
    assert r.height_m == pytest.approx(h, abs=0.03)
    assert abs(wrap90(r.rel_yaw_deg - rel)) < 3.0
    assert -90 < r.rel_yaw_deg <= 90
    # full_view: 참값 바깥 꼭짓점이 모두 화면 안(여유 포함)인지와 같아야 한다 (esp32 30cm는 화면에 다 안 들어갈 수 있음)
    from bridge.synthetic import photo_corners_m
    v = cam.view(drone[0], drone[1], z, (yaw - settings.mount_yaw(mode)) % 360)
    tc = v.project(photo_corners_m(ph.center_m, ph.long_axis_deg, 0.085, 0.115))
    m = settings.inspect.edge_margin_px + 1
    inside = bool(np.all((tc[:, 0] >= m) & (tc[:, 0] <= img.shape[1] - 1 - m) & (tc[:, 1] >= m) & (tc[:, 1] <= img.shape[0] - 1 - m)))
    if inside:
        assert r.full_view
    if mode == "tt_down":
        assert r.full_view   # TT 하단(320x240, 75.5°)은 30cm에서도 사진 전체가 보인다
    p = r.payload(123.4, mode)
    assert set(p) == {"forward_m", "right_m", "height_m", "rel_yaw_deg", "full_view", "ts", "mode"}
    json.dumps(p)


def test_size_check_rejects_wrong_height(settings, photo_scene):
    """크기 검사: 높이 기준이 계산 높이와 size_tol 넘게 다르면 버린다 (작은 검은 테두리 인쇄물·태그 오인 방지)."""
    ph = PHOTOS[0]
    img, cam = _render(settings, photo_scene, (*ph.center_m, 0.5, 0.0))
    det = BorderDetector(settings.inspect)
    mount = settings.tt_mount_yaw_deg
    assert det.measure(img, 0.0, cam.K, np.zeros(5), mount, ref_height_m=0.5).seen
    r = det.measure(img, 0.0, cam.K, np.zeros(5), mount, ref_height_m=0.25)
    assert not r.seen and "크기" in r.status


def test_no_detection_without_border_photos(settings):
    """AprilTag(4cm 정사각형)·건물 윤곽·예전 슬롯 사진(더 작은 검은 테두리)은 사진으로 보지 않는다 (높이 기준 있음)."""
    det = BorderDetector(settings.inspect)
    rng = np.random.default_rng(7)
    seen = []
    for kind in ("tags", "photos"):
        scene = MapScene(settings.map_w_m, kind, settings.extra_tags)
        for k in range(30):
            x, y = rng.uniform(0.2, 2.3, 2)
            z = float(rng.choice([0.3, 0.5, 0.8]))
            img, cam = _render(settings, scene, (x, y, z, rng.uniform(0, 360)), seed=k)
            r = det.measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg, ref_height_m=z)
            if r.seen:
                seen.append((kind, round(x, 2), round(y, 2), z, r.line()))
    assert not seen


def test_tags_only_close_up(settings):
    """태그 바로 위 30cm (태그가 크게 보여도) — 정사각형이라 비율 검사에서 빠진다 (높이 기준 없이도)."""
    import json as _json
    from bridge import teammate
    tags = _json.loads(teammate.map_file("apriltag_map.json", False).read_text(encoding="utf-8"))
    det = BorderDetector(settings.inspect)
    scene = MapScene(settings.map_w_m, "tags", settings.extra_tags)
    items = tags["tags"] if isinstance(tags, dict) and "tags" in tags else tags
    n = 0
    for t in items[:8]:
        c = t.get("center_m") or t.get("center") or t.get("center_xy_m")
        if c is None:
            continue
        img, cam = _render(settings, scene, (float(c[0]), float(c[1]), 0.3, 20.0), seed=n)
        r = det.measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg)
        assert not r.seen, r.line()
        n += 1
    assert n >= 4


def _pic_gray(index):
    return cv2.cvtColor(demo_picture(index), cv2.COLOR_BGR2GRAY)


def _ncc(a, b):
    a = cv2.resize(a, (b.shape[1], b.shape[0]), interpolation=cv2.INTER_AREA).astype(np.float32)
    b = b.astype(np.float32)
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


def _upright_score(crop, idx):
    """자른 사진이 원본 시험 그림과 같은 방향이면 +, 180° 돌았으면 -."""
    pic = _pic_gray(idx)
    g = crop if crop.ndim == 2 else cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return _ncc(g, pic) - _ncc(g, cv2.rotate(pic, cv2.ROTATE_180))


@pytest.mark.parametrize("idx,yaw", [(0, 0.0), (0, 160.0), (1, 250.0), (2, 20.0), (2, 200.0)])
def test_map_position_and_crop_up_is_map_up(settings, photo_scene, idx, yaw):
    """위치 계산(AprilTag)과 같이: 사진 지도 위치, 자른 사진 위쪽 = 지도 위쪽(+y)에 가까운 끝 (드론 방향과 무관)."""
    ph = PHOTOS[idx]
    loc = make_localizer("tt_down", settings)
    det = BorderDetector(settings.inspect)
    drone = (ph.center_m[0] + 0.03, ph.center_m[1] - 0.02, 0.5, yaw)
    got, errs = None, []
    for i in range(8):
        img, cam = _render(settings, photo_scene, drone, seed=100 + i)
        res = loc.process(img, i * 0.1)
        K, dist = loc.camera_matrix(img.shape[1], img.shape[0])
        r = det.measure(img, i * 0.1, K, dist, settings.tt_mount_yaw_deg, drone=res if res.ok else None,
                        ref_height_m=0.5)
        assert r.seen, r.status
        if r.x_m is not None:
            got = (r, img)
            errs.append(math.hypot(r.x_m - ph.center_m[0], r.y_m - ph.center_m[1]))
    assert got is not None, "드론 위치를 측정한 장이 없음"
    r, img = got
    # 지도 위치 오차 = 드론 위치 계산(AprilTag) 오차 + 사진 상대 위치 오차 (UGV 시험과 같은 기준)
    assert float(np.median(errs)) < 0.04 and max(errs) < 0.06, errs
    assert abs(wrap90(r.axis_map_deg - ph.long_axis_deg)) < 4.0
    crop = rectify(img, r, settings.inspect, settings.crop_width_px)
    assert crop.shape[1] == settings.crop_width_px
    assert crop.shape[0] == round(settings.crop_width_px * settings.inspect.photo_long_cm / settings.inspect.photo_short_cm)
    top_is_photo_top = math.cos(math.radians(ph.long_axis_deg)) >= 0   # 인쇄물 위쪽이 지도 위쪽에 가까운가
    score = _upright_score(crop, idx)
    assert (score > 0.2) if top_is_photo_top else (score < -0.2), score


@pytest.mark.parametrize("yaw,upright", [(0.0, True), (40.0, True), (180.0, False), (230.0, False)])
def test_crop_up_is_drone_forward_without_map(settings, photo_scene, yaw, upright):
    """드론 지도 방향을 모르면 드론 앞쪽에 가까운 끝이 위. 사진 0(위쪽 = 지도 위쪽)을 드론이 yaw로 볼 때."""
    ph = PHOTOS[0]
    img, cam = _render(settings, photo_scene, (*ph.center_m, 0.3, yaw), seed=3)
    r = BorderDetector(settings.inspect).measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg,
                                                 ref_height_m=0.3)
    assert r.seen and r.axis_map_deg is None
    assert plus_y_is_up(r) == (math.cos(math.radians(r.axis_body_deg)) >= 0)
    crop = rectify(img, r, settings.inspect, settings.crop_width_px)
    score = _upright_score(crop, 0)
    assert (score > 0.2) if upright else (score < -0.2), score


def test_crop_include_border(settings, photo_scene):
    ph = PHOTOS[1]
    img, cam = _render(settings, photo_scene, (*ph.center_m, 0.3, 30.0), seed=4)
    r = BorderDetector(settings.inspect).measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg,
                                                 ref_height_m=0.3)
    cfg = dataclasses.replace(settings.inspect, crop_include_border=True)
    crop = rectify(img, r, cfg, 340)
    assert crop.shape == (460, 340)                                  # 17×23 비율
    edge = np.r_[crop[:6].ravel(), crop[-6:].ravel(), crop[:, :6].ravel(), crop[:, -6:].ravel()]
    assert np.median(edge) < settings.inspect.max_border_gray       # 테두리(검정)가 가장자리에


def test_partial_view_not_full(settings, photo_scene):
    """사진이 화면 가장자리에 걸리면 full_view = false (보이면) — 촬영에는 쓰지 않는다."""
    ph = PHOTOS[2]
    det = BorderDetector(settings.inspect)
    n_seen = 0
    for k, dx in enumerate((0.26, 0.28, 0.30)):   # 드론 뒤쪽(화면 가로 끝, 반폭 약 39cm)으로 사진이 걸침
        img, cam = _render(settings, photo_scene, (ph.center_m[0] + dx, ph.center_m[1], 0.5, 90.0), seed=k)
        r = det.measure(img, 0.0, cam.K, np.zeros(5), settings.tt_mount_yaw_deg, ref_height_m=0.5)
        if r.seen:
            n_seen += 1
            assert not r.full_view
            assert (r.corners[:, 0].min() < settings.inspect.edge_margin_px
                    or r.corners[:, 0].max() > img.shape[1] - 1 - settings.inspect.edge_margin_px
                    or r.corners[:, 1].min() < settings.inspect.edge_margin_px
                    or r.corners[:, 1].max() > img.shape[0] - 1 - settings.inspect.edge_margin_px)
    assert n_seen >= 1   # 안쪽 윤곽(13x19)만으로도 찾는다 (바깥은 화면에 잘림)


# ---------------------------------------------------------------- 설정·연결 프로그램

def test_config_inspect_and_demo_photos(settings, tmp_path):
    i = settings.inspect
    assert (i.outer_short_m, i.outer_long_m) == pytest.approx((0.17, 0.23))
    assert settings.demo_photos and all(len(d.center_m) == 2 for d in settings.demo_photos)
    text = settings.source.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not ln.strip().startswith("method")]
    p = tmp_path / "s.toml"
    p.write_text("\n".join(lines), encoding="utf-8")
    assert config.load(p).method == "border"                       # [incident] method 기본값


def test_slot_capture_off_in_border_mode(settings):
    assert isinstance(make_capture(dataclasses.replace(settings, method="border")), NoCapture)
    assert isinstance(make_capture(dataclasses.replace(settings, method="slot")), SlotCapture)
    assert make_capture(dataclasses.replace(settings, method="border")).check(None, None, 0.0) == []


def test_video_link_photo_capture_message(settings):
    got = []
    v = VideoLink(settings.server_url, lambda m: None, lambda: {}, dry_run=True, on_capture=got.append)
    v._on_text(json.dumps({"type": "photo_capture", "id": "cap-3"}))
    v._on_text(json.dumps({"type": "vision_mode", "mode": "tt_down"}))
    assert got == ["cap-3"]
    VideoLink(settings.server_url, lambda m: None, lambda: {}, dry_run=True)._on_text(
        json.dumps({"type": "photo_capture", "id": "cap-4"}))      # 콜백 없으면 경고만


def test_http_sender_photo_rel_dry_run(settings):
    out = []
    s = HttpSender(settings.server_url, dry_run=True, printer=out.append)
    s.start()
    try:
        s.send_photo_rel({"forward_m": 0.1, "right_m": 0.0, "height_m": 0.5, "rel_yaw_deg": 5.0})
        t0 = time.monotonic()
        while s.stats["photo_rel_sent"] == 0 and time.monotonic() - t0 < 2:
            time.sleep(0.01)
    finally:
        s.stop()
    assert s.stats["photo_rel_sent"] == 1
    assert any("/vision/photo_rel" in o for o in out)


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


def _bridge(settings, **inspect_kw):
    from bridge.app import Bridge, parse_args
    s = dataclasses.replace(settings, method="border",
                            inspect=dataclasses.replace(settings.inspect, enabled=True, **inspect_kw))
    b = Bridge(s, parse_args(["--dry-run", "--synthetic", "off", "--mode", "tt_down"]))
    b.sender = FakeSender()
    b.localizer = make_localizer("tt_down", s)
    return b


def _frames(settings, scene, drone, n, seed=0):
    out = []
    for i in range(n):
        img, _ = _render(settings, scene, drone, seed=seed + i)
        out.append(Frame(i + 1, img, 1000.0 + i * 0.1, time.monotonic(), drone, None))
    return out


def test_bridge_photo_rel_and_capture(settings, photo_scene):
    b = _bridge(settings)
    assert b.border is not None and isinstance(b.capture, NoCapture)
    ph = PHOTOS[0]
    drone = (ph.center_m[0] + 0.02, ph.center_m[1], 0.5, 0.0)
    frames = _frames(settings, photo_scene, drone, 6)
    for f in frames[:3]:
        b.process_frame(f)
    assert b.sender.photo_rel, "사진 상대 위치를 보내야 함"
    p = b.sender.photo_rel[0]
    assert p["mode"] == "tt_down" and -90 < p["rel_yaw_deg"] <= 90 and p["full_view"] is True
    assert not b.sender.incidents                                  # 촬영 요청 전에는 사진을 보내지 않는다
    b.request_capture("cap-3")
    for f in frames[3:]:
        b.process_frame(f)
    assert len(b.sender.incidents) == 1                            # 요청 하나에 사진 하나
    inc = b.sender.incidents[0]
    assert inc["method"] == "border" and inc["capture_id"] == "cap-3"
    assert inc["slot"] is None and inc["place"] is None and inc["detection"] is None
    assert inc["mode"] == "tt_down"
    jpg = base64.b64decode(inc["photo_jpeg_b64"])
    assert len(jpg) <= settings.max_photo_kb * 1024
    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_UNCHANGED)
    assert img.shape[1] == settings.crop_width_px and img.shape[0] > img.shape[1]   # 세로로 긴 사진
    if "x_m" in inc:   # 드론 위치를 측정한 장이면 사진 중심 지도 좌표
        assert math.hypot(inc["x_m"] - ph.center_m[0], inc["y_m"] - ph.center_m[1]) < 0.03
        assert "drone" in inc
    assert _upright_score(img, 0) > 0.2 if "x_m" in inc else True


def test_bridge_capture_timeout_sends_nothing(settings, photo_scene):
    b = _bridge(settings, capture_wait_s=0.5)
    b.request_capture("cap-9")
    far = _frames(settings, photo_scene, (2.0, 0.4, 0.5, 0.0), 2)   # 사진 없는 곳
    for f in far:
        b.process_frame(f)
    assert b._capture_req is not None
    b.capture_tick(time.monotonic() + 1.0)                          # 마감 지남
    assert b._capture_req is None
    ph = PHOTOS[0]
    for f in _frames(settings, photo_scene, (*ph.center_m, 0.5, 0.0), 2):
        b.process_frame(f)
    assert not b.sender.incidents                                  # 마감 뒤에는 보내지 않는다


def test_bridge_overlay_draws_border(settings, photo_scene):
    from bridge.border import draw_overlay, overlay_text
    b = _bridge(settings)
    ph = PHOTOS[1]
    f = _frames(settings, photo_scene, (*ph.center_m, 0.4, 0.0), 1)[0]
    b.process_frame(f)
    assert b.border_last is not None and b.border_last.seen
    ov = draw_overlay(f.image, b.border_last)
    assert ov.ndim == 3 and np.any(ov[..., 1].astype(int) - ov[..., 2].astype(int) > 100)   # 초록 테두리
    assert overlay_text(ov, None, row=1).shape == ov.shape
