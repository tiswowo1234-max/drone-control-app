"""mode 4: 태그 옆 고정 사진 확인 (API v0.11 16장).

가짜 드론(mock, 카메라 위치 사용) + 가짜 카메라(참값 위치를 VisionProvider에 넣음 = 태그로 잰 위치)
+ 선택적으로 테두리 관측(on_photo_relative) + 가짜 연결 프로그램(촬영 요청 → 사건)."""
import asyncio
import json
import math
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from drone_server.app import create_app, tag_photo_json
from drone_server.backends.mock import MockBackend
from drone_server.controller import Controller, PhotoRel
from drone_server.settings import IncidentCfg, InspectCfg, MockCfg, TagPhotoCfg, load_settings
from drone_server.tags import tag_photo_geometry


def run(coro):
    return asyncio.run(coro)


def cmd(cid, name, **kw):
    return {"type": "cmd", "id": cid, "cmd": name, **kw}


def codes(events):
    return [e["code"] for e in events if e.get("type") == "event"]


def m4_settings(settings, method="tag_photo", **tp):
    i = InspectCfg(enabled=True, gain_per_s=1.0, vz_gain_per_s=1.0, settle_s=0.3, lost_s=0.3, coast_s=0.8,
                   align_timeout_s=20.0, capture_timeout_s=1.0)
    lim = replace(settings.limits, min_alt_cm=30.0, default_alt_cm=50.0)
    return replace(settings, mock=MockCfg(time_scale=4.0, pos_source="vision"), inspect=i, limits=lim,
                   incident=IncidentCfg(method=method), tag_photo=TagPhotoCfg(**tp))


class FakeLink:
    def __init__(self):
        self.mode = "tt_down"
        self.requests = []
        self.ctrl = None

    async def request_capture(self, cap_id, expected=None):
        self.requests.append((cap_id, expected))
        asyncio.get_running_loop().call_later(0.1, self.ctrl.on_incident, cap_id)
        return True

    def state(self):
        return {}


async def setup(settings, flying=True, start=(150.0, 160.0)):
    b = MockBackend(settings)
    await b.connect()
    b.flying = flying
    for p in (b.pose, b.truth):
        p.x_cm, p.y_cm, p.z_cm = start[0], start[1], (50.0 if flying else 0.0)
    events = []

    async def emit(m):
        events.append(m)

    link = FakeLink()
    c = Controller(settings, b, emit, vision_link=link)
    link.ctrl = c
    return b, c, events, link


async def camera(c, b, geo, border="real", period=0.05):
    """태그로 잰 위치(참값)를 계속 넣고, border='real'이면 실제 사진 테두리, 'far'면 엉뚱한 곳(30cm 옆), None이면 테두리 없음."""
    cx, cy = geo["center_cm"]
    while True:
        await asyncio.sleep(period)
        b.telemetry()
        t = b.truth
        if t.z_cm > 5:
            b.vision.submit(t.x_cm, t.y_cm, t.yaw_deg)
        if border is not None:
            ox = 30.0 if border == "far" else 0.0
            dx, dy = cx + ox - t.x_cm, cy - t.y_cm
            r = math.radians(t.yaw_deg)
            rel = (geo["axis_deg"] - t.yaw_deg + 90) % 180 - 90
            if abs(dx) < 40 and abs(dy) < 40:
                await c.on_photo_relative(PhotoRel(dx * math.sin(r) + dy * math.cos(r),
                                                   dx * math.cos(r) - dy * math.sin(r), t.z_cm, rel, True, None))


async def wait_for(pred, timeout=25.0):
    t_end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > t_end:
            raise AssertionError("시간 초과")
        await asyncio.sleep(0.02)


# ================================================================ 사진 위치 (16.1)

def test_geometry_from_tag_6():
    s = load_settings()
    g = tag_photo_geometry(s)
    assert g["anchor_tag_id"] == 6
    # 6번 태그 중심 (160.6, 175.3), 태그 위쪽 = 지도 반시계 약 32.4° → 14cm(인쇄물 2.5 + 사진 11.5) 위
    assert g["center_cm"] == pytest.approx((153.1, 187.1), abs=0.2)
    assert g["axis_deg"] == pytest.approx(327.6, abs=0.3)
    tl, tr, br, bl = g["corners_cm"]
    side = lambda a, b: math.hypot(a[0] - b[0], a[1] - b[1])
    assert side(tl, tr) == pytest.approx(17.0, abs=0.01) and side(tr, br) == pytest.approx(23.0, abs=0.01)
    # 아랫변(BL-BR) 가운데 = 태그 인쇄물 윗변 가운데 (맞닿음)
    mid = ((bl[0] + br[0]) / 2, (bl[1] + br[1]) / 2)
    assert mid == pytest.approx((159.3, 177.4), abs=0.3)
    # 위쪽(TL·TR)이 태그에서 먼 쪽
    assert side(tl, (160.6, 175.3)) > side(bl, (160.6, 175.3))


def test_geometry_gap_and_missing_tag():
    s = load_settings()
    g0 = tag_photo_geometry(s)
    g3 = tag_photo_geometry(replace(s, tag_photo=replace(s.tag_photo, gap_cm=3.0)))
    assert math.hypot(g3["center_cm"][0] - g0["center_cm"][0], g3["center_cm"][1] - g0["center_cm"][1]) == pytest.approx(3.0, abs=0.01)
    assert tag_photo_geometry(replace(s, tag_photo=replace(s.tag_photo, anchor_tag_id=999))) is None
    assert tag_photo_json(replace(s, tag_photo=replace(s.tag_photo, anchor_tag_id=999))) is None
    j = tag_photo_json(s)
    assert j["center_cm"] == {"x_cm": 153.1, "y_cm": 187.1} and len(j["corners_cm"]) == 4


# ================================================================ 명령 (16.2)

def test_photo_check_rejections(settings):
    async def go():
        s = m4_settings(settings, method="border")
        b, c, ev, _ = await setup(s)
        assert (await c.handle_cmd(cmd("1", "photo_check")))["error"] == "BAD_REQUEST"      # mode 4 아님
        c2 = Controller(replace(m4_settings(settings), tag_photo=TagPhotoCfg(anchor_tag_id=999)), b)
        ack = await c2.handle_cmd(cmd("2", "photo_check"))
        assert ack["error"] == "BAD_REQUEST" and "999" in ack["message"]
        s4 = m4_settings(settings)
        _, c3, _, _ = await setup(s4)
        c3.mode = "taking_off"
        assert (await c3.handle_cmd(cmd("3", "photo_check")))["error"] == "BUSY"
        c3.mode = "landing"
        assert (await c3.handle_cmd(cmd("4", "photo_check")))["error"] == "BUSY"
        b.battery = 5
        _, c4, _, _ = await setup(s4)
        c4.b.battery = 5
        assert (await c4.handle_cmd(cmd("5", "photo_check")))["error"] == "LOW_BATTERY"
    run(go())


def test_set_incident_mode_accepts_tag_photo(settings):
    async def go():
        s = m4_settings(settings, method="border")
        b, c, _, _ = await setup(s, flying=False)
        assert (await c.handle_cmd(cmd("1", "set_incident_mode", mode="tag_photo")))["ok"]
        assert c.incident_mode == "tag_photo" and c.state_message()["incident_mode"] == "tag_photo"
    run(go())


# ================================================================ 미션 (16.3)

@pytest.mark.parametrize("border,tag_only", [("real", False), (None, True), ("far", True)])
def test_mission_aligns_with_border_or_tag(settings, border, tag_only):
    async def go():
        s = m4_settings(settings)
        b, c, ev, link = await setup(s)
        geo = c.tag_photo_geo
        cam = asyncio.create_task(camera(c, b, geo, border))
        try:
            assert (await c.handle_cmd(cmd("1", "photo_check")))["ok"]
            assert c.mode == "inspecting" and c.target == pytest.approx(geo["center_cm"])
            await wait_for(lambda: link.requests)
            t = b.truth
            cx, cy = geo["center_cm"]
            assert math.hypot(t.x_cm - cx, t.y_cm - cy) < 4.0                 # 사진 중심 위
            rel = (geo["axis_deg"] - t.yaw_deg + 90) % 180 - 90
            assert abs(rel) <= s.inspect.yaw_tol_deg + 1                       # 긴 변 = 앞뒤
            assert t.z_cm == pytest.approx(30.0, abs=s.inspect.alt_tol_cm + 1)
            cap_id, expected = link.requests[0]
            assert expected["center_m"] == pytest.approx([cx / 100, cy / 100], abs=1e-3)
            assert len(expected["corners_m"]) == 4 and expected["axis_deg"] == pytest.approx(geo["axis_deg"], abs=0.01)
            await wait_for(lambda: c.mode == "hovering" and not c.busy)
        finally:
            cam.cancel()
        cs = codes(ev)
        assert cs[0] == "PHOTO_CHECK_START" and cs[-1] == "INSPECT_DONE"
        assert ("PHOTO_CHECK_TAG_ONLY" in cs) is tag_only
        assert b.truth.z_cm >= 50.0 - s.inspect.alt_tol_cm
    run(go())


def test_mission_takes_off_first_when_landed(settings):
    async def go():
        s = m4_settings(settings)
        b, c, ev, link = await setup(s, flying=False)
        cam = asyncio.create_task(camera(c, b, c.tag_photo_geo, "real"))
        try:
            assert (await c.handle_cmd(cmd("1", "photo_check")))["ok"]
            assert c.mode == "taking_off"
            await wait_for(lambda: link.requests)
            await wait_for(lambda: c.mode == "hovering" and not c.busy)
        finally:
            cam.cancel()
        assert b.flying and codes(ev)[-1] == "INSPECT_DONE"
    run(go())


def test_mission_lost_when_no_pose_and_no_border(settings):
    async def go():
        s = m4_settings(settings)
        b, c, ev, link = await setup(s)
        # 카메라 없음: 태그 위치도 테두리도 안 옴
        assert (await c.handle_cmd(cmd("1", "photo_check")))["ok"]
        await wait_for(lambda: c.mode == "hovering" and not c.busy)
        assert "PHOTO_LOST" in codes(ev) and not link.requests
    run(go())


@pytest.mark.parametrize("name,want", [("stop", "hovering"), ("land", "idle")])
def test_stop_and_land_preempt_mission(settings, name, want):
    async def go():
        s = m4_settings(settings)
        b, c, ev, link = await setup(s)
        cam = asyncio.create_task(camera(c, b, c.tag_photo_geo, "real"))
        try:
            await c.handle_cmd(cmd("1", "photo_check"))
            await asyncio.sleep(0.3)
            assert (await c.handle_cmd(cmd("2", name)))["ok"]
            await wait_for(lambda: c.mode == want and not c.busy)
        finally:
            cam.cancel()
        assert b._vel == (0.0, 0.0, 0.0, 0.0) and not link.requests
    run(go())


# ================================================================ HTTP: config, 사건, LLM

def test_config_and_tag_photo_incident(settings, monkeypatch):
    from drone_server import app as app_module
    from drone_server import detector as det
    monkeypatch.setattr(app_module, "make_detector", lambda cfg: det.FakeDetector(cfg, delay_s=0.0))
    s = replace(m4_settings(settings), incident=IncidentCfg(method="tag_photo", detect=True, detect_backend="fake"))
    import base64
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 64 + b"\xff\xd9"
    with TestClient(create_app(s, MockBackend(s))) as client, client.websocket_connect("/ws") as ws:
        cfg = json.loads(ws.receive_text())
        assert cfg["incident_modes"] == ["border", "slot", "tag", "tag_photo"]
        assert cfg["tag_photo"]["anchor_tag_id"] == 6 and cfg["tag_photo"]["center_cm"] == {"x_cm": 153.1, "y_cm": 187.1}
        r = client.post("/vision/incident", json={"photo_jpeg_b64": base64.b64encode(jpeg).decode(), "method": "tag_photo",
                                                  "crop_source": "tag", "capture_id": "cap-1", "x_m": 1.531, "y_m": 1.871})
        assert r.json()["ok"]
        for _ in range(80):
            m = json.loads(ws.receive_text())
            if m["type"] == "incident":
                assert m["incident"]["method"] == "tag_photo" and m["incident"]["crop_source"] == "tag"
                assert m["incident"]["detection_status"] == "pending"          # mode 4도 LLM
                break
        bad = client.post("/vision/incident", json={"photo_jpeg_b64": base64.b64encode(jpeg).decode(),
                                                    "method": "tag_photo", "crop_source": "x"})
        assert bad.status_code == 400


def test_settings_toml_tag_photo():
    s = load_settings()
    assert s.tag_photo.anchor_tag_id == 6 and s.tag_photo.gap_cm == 0.0
    assert s.incident.method == "border"            # 서버를 켰을 때 기본은 그대로 mode 1 (mode 4는 앱에서 고름)
    assert s.tag_photo.border_max_offset_cm > 0 and s.tag_photo.tag_fix_max_age_s > 0
