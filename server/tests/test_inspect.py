"""검은 테두리 사진 확인 + LLM 판별 (API v0.9 14장).

가짜 드론(mock, 4배속) + '가짜 카메라'(드론 참값 위치와 사진 위치로 드론 기준 사진 위치를 계산해
on_photo_relative로 넣음) + 가짜 연결 프로그램(촬영 요청을 받으면 사건을 보고한 것처럼 on_incident).
"""
import asyncio
import base64
import json
import math
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from drone_server import app as app_module
from drone_server import detector as det
from drone_server.app import create_app
from drone_server.backends.mock import MockBackend
from drone_server.controller import Controller, PhotoRel, inspect_alt_cm
from drone_server.settings import BridgeCfg, IncidentCfg, InspectCfg, MockCfg, PhotoSlot

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64 + b"\xff\xd9"


def run(coro):
    return asyncio.run(coro)


def cmd(cid, name, **kw):
    return {"type": "cmd", "id": cid, "cmd": name, **kw}


def codes(events):
    return [e["code"] for e in events if e.get("type") == "event"]


def inspect_settings(settings, **kw):
    # 가짜 드론 4배속 → 속도 이득은 작게, 시간 값은 짧게
    i = InspectCfg(enabled=True, gain_per_s=1.0, vz_gain_per_s=1.0, settle_s=0.3, lost_s=0.3, coast_s=0.8,
                   align_timeout_s=20.0, capture_timeout_s=1.0, trigger_min_obs=3, trigger_window_s=1.0)
    i = replace(i, **kw)
    lim = replace(settings.limits, min_alt_cm=30.0, default_alt_cm=50.0)
    return replace(settings, mock=MockCfg(time_scale=4.0), inspect=i, limits=lim,
                   incident=IncidentCfg(method="border"))


class Photo:
    """지도 위 사진. axis = 긴 변 방향 (지도 위쪽 0°, 시계 +)."""

    def __init__(self, x, y, axis=0.0):
        self.x, self.y, self.axis = x, y, axis
        self.visible = True

    def relative_to(self, d) -> PhotoRel:
        dx, dy = self.x - d.x_cm, self.y - d.y_cm
        r = math.radians(d.yaw_deg)
        fwd = dx * math.sin(r) + dy * math.cos(r)
        right = dx * math.cos(r) - dy * math.sin(r)
        rel = (self.axis - d.yaw_deg + 90.0) % 180.0 - 90.0     # 축이라 180° 주기, (-90, 90]
        if rel == -90.0:
            rel = 90.0
        return PhotoRel(fwd, right, d.z_cm, rel, True, (self.x, self.y))


class FakeLink:
    """VisionLink 대신: 촬영 요청이 오면 조금 뒤 사건이 들어온 것처럼 한다."""

    def __init__(self, answer=True):
        self.mode = "tt_down"
        self.answer = answer
        self.requests = []
        self.ctrl = None

    async def request_capture(self, cap_id):
        self.requests.append(cap_id)
        if self.answer:
            asyncio.get_running_loop().call_later(0.1, self.ctrl.on_incident, cap_id)
        return True

    def state(self):
        return {}


async def setup(settings, start=(100.0, 100.0), z=50.0, link=None):
    b = MockBackend(settings)
    await b.connect()
    b.flying = True
    for p in (b.pose, b.truth):
        p.x_cm, p.y_cm, p.z_cm = start[0], start[1], z
    events = []

    async def emit(m):
        events.append(m)

    link = link or FakeLink()
    c = Controller(settings, b, emit, vision_link=link)
    link.ctrl = c
    return b, c, events, link


async def camera(c, b, photo, period=0.05, stop_when=None):
    while True:
        await asyncio.sleep(period)
        b.telemetry()   # 가짜 드론 속도 적분
        if photo.visible:
            await c.on_photo_relative(photo.relative_to(b.truth))


async def wait_for(pred, timeout=15.0):
    t_end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > t_end:
            raise AssertionError("시간 초과")
        await asyncio.sleep(0.02)


# ================================================================ 촬영 높이

def test_inspect_alt_math(settings):
    s = replace(settings, inspect=InspectCfg(enabled=True, min_alt_cm=0.0),
                limits=replace(settings.limits, min_alt_cm=0.0))
    # TT 하단: 320x240, 75.5°, 장착 -90° → 긴 변(23cm)이 화면 가로. 23 / (2 tan 37.75° x 0.8) ≈ 18.6cm
    th = math.tan(math.radians(75.5 / 2))
    assert inspect_alt_cm(s, "tt_down") == pytest.approx(max(23 / (2 * th * 0.8), 17 / (2 * th * 0.75 * 0.8)))
    assert inspect_alt_cm(s, "tt_down") == pytest.approx(18.6, abs=0.2)
    # ESP32: 장착 0° → 긴 변이 화면 세로(240px) → 더 높이
    tv = math.tan(math.radians(68 / 2)) * 0.75
    assert inspect_alt_cm(s, "esp32") == pytest.approx(23 / (2 * tv * 0.8))
    # 하한: [inspect] min_alt_cm 30 (사용자 결정), [limits] min_alt_cm
    assert inspect_alt_cm(replace(s, inspect=InspectCfg(min_alt_cm=30.0)), "tt_down") == 30.0
    assert inspect_alt_cm(replace(s, limits=replace(s.limits, min_alt_cm=45.0)), "tt_down") == 45.0


def test_real_settings_inspect_alt_is_30():
    from drone_server.settings import load_settings
    s = load_settings()
    assert s.incident.method == "border" and s.inspect.enabled
    assert inspect_alt_cm(s, "tt_down") == 30.0


# ================================================================ 시작 조건

def test_not_armed_does_not_trigger(settings):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, _ = await setup(s)
        c.mode = "hovering"
        photo = Photo(105, 100)
        for _ in range(5):
            assert await c.on_photo_relative(photo.relative_to(b.truth)) is False
        assert c.mode == "hovering" and not c.busy and "PHOTO_FOUND" not in codes(ev)
    run(go())


def test_disabled_or_slot_method_does_not_arm(settings):
    async def go():
        for s in (inspect_settings(settings, enabled=False),
                  replace(inspect_settings(settings), incident=IncidentCfg(method="slot"))):
            b, c, ev, _ = await setup(s)
            assert (await c.handle_cmd(cmd("1", "goto", x_cm=200, y_cm=200)))["ok"]
            assert c.inspect_armed is False
            await c.handle_cmd(cmd("2", "stop"))
    run(go())


def test_trigger_needs_several_observations_and_only_once_per_goto(settings):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, link = await setup(s)
        assert (await c.handle_cmd(cmd("1", "goto", x_cm=200, y_cm=200)))["ok"]
        assert c.inspect_armed and c.mode == "moving"
        photo = Photo(105, 100)
        assert await c.on_photo_relative(photo.relative_to(b.truth)) is False
        assert await c.on_photo_relative(photo.relative_to(b.truth)) is False
        assert await c.on_photo_relative(photo.relative_to(b.truth)) is True    # 3번째
        assert c.mode == "inspecting" and c.inspect_armed is False and c.target == (105, 100)
        await c.handle_cmd(cmd("2", "stop"))
        assert c.mode == "hovering" and not c.inspect_armed
        for _ in range(5):   # 다음 출동 전에는 다시 시작하지 않는다
            assert await c.on_photo_relative(photo.relative_to(b.truth)) is False
    run(go())


def test_recently_inspected_photo_is_skipped_unless_it_is_the_target(settings):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, _ = await setup(s)
        photo = Photo(105, 100)
        await c.handle_cmd(cmd("1", "goto", x_cm=200, y_cm=200))
        for _ in range(3):
            trig = await c.on_photo_relative(photo.relative_to(b.truth))
        assert trig is True
        await c.handle_cmd(cmd("2", "stop"))
        # 다른 곳으로 출동 → 방금 본 사진은 건너뜀 (지도 위치 없이 드론 기준 위치만 와도)
        await c.handle_cmd(cmd("3", "goto", x_cm=200, y_cm=200))
        for _ in range(5):
            rel = replace(photo.relative_to(b.truth), map_xy=None)
            assert await c.on_photo_relative(rel) is False
        # 다른 사진은 확인한다
        other = Photo(b.truth.x_cm + 10, b.truth.y_cm + 60)
        await c.handle_cmd(cmd("4", "goto", x_cm=200, y_cm=200))
        for _ in range(3):
            trig = await c.on_photo_relative(other.relative_to(b.truth))
        assert trig is True
        await c.handle_cmd(cmd("5", "stop"))
        # 그 사진으로 다시 출동하면 다시 확인한다
        await c.handle_cmd(cmd("6", "goto", x_cm=106, y_cm=101))
        for _ in range(3):
            trig = await c.on_photo_relative(photo.relative_to(b.truth))
        assert trig is True
        await c.handle_cmd(cmd("7", "stop"))
        # revisit_s가 지나면 다시 확인
        c._inspected = [(x, y, t - 1000) for x, y, t in c._inspected]
        await c.handle_cmd(cmd("8", "goto", x_cm=200, y_cm=200))
        for _ in range(3):
            trig = await c.on_photo_relative(other.relative_to(b.truth))
        assert trig is True
        await c.handle_cmd(cmd("9", "stop"))
    run(go())


def test_old_observations_outside_window_do_not_count(settings):
    async def go():
        s = inspect_settings(settings, trigger_window_s=0.2)
        b, c, ev, _ = await setup(s)
        await c.handle_cmd(cmd("1", "goto", x_cm=200, y_cm=200))
        photo = Photo(105, 100)
        for _ in range(4):
            assert await c.on_photo_relative(photo.relative_to(b.truth)) is False
            await asyncio.sleep(0.15)
        await c.handle_cmd(cmd("2", "stop"))
    run(go())


def test_no_trigger_while_taking_off(settings):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, _ = await setup(s)
        c.inspect_armed, c.mode = True, "taking_off"
        photo = Photo(105, 100)
        for _ in range(5):
            assert await c.on_photo_relative(photo.relative_to(b.truth)) is False
    run(go())


# ================================================================ 정렬·촬영 전체

@pytest.mark.parametrize("axis", [0.0, 37.0, -60.0])
def test_full_inspection_aligns_descends_captures_and_climbs(settings, axis):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, link = await setup(s, start=(100.0, 100.0), z=50.0)
        assert (await c.handle_cmd(cmd("1", "goto", x_cm=220, y_cm=100)))["ok"]
        await wait_for(lambda: b.truth.x_cm > 110)                # 출동 중 (동쪽으로)
        photo = Photo(b.truth.x_cm + 15, b.truth.y_cm - 8, axis)   # 지나가는 길 옆의 사진
        cam = asyncio.create_task(camera(c, b, photo))
        try:
            await wait_for(lambda: c.mode == "inspecting", 3)
            await wait_for(lambda: link.requests, 20)             # 촬영 요청까지 갔다
            t = b.truth
            # 촬영 순간: 사진 중심 위, 긴 변 = 드론 앞뒤, 높이 = 30cm
            assert math.hypot(t.x_cm - photo.x, t.y_cm - photo.y) < 4.0
            rel = (axis - t.yaw_deg + 90) % 180 - 90
            assert abs(rel) <= s.inspect.yaw_tol_deg + 1
            assert t.z_cm == pytest.approx(30.0, abs=s.inspect.alt_tol_cm + 1)
            await wait_for(lambda: c.mode == "hovering" and not c.busy, 15)
        finally:
            cam.cancel()
        assert b.truth.z_cm >= 50.0 - s.inspect.alt_tol_cm            # 비행 고도로 돌아감
        assert b._vel == (0.0, 0.0, 0.0, 0.0)                         # 멈춰 있음
        cs = codes(ev)
        assert cs[-1] == "INSPECT_DONE" and "PHOTO_FOUND" in cs and c.target is None
        assert "PHOTO_LOST" not in cs and "PHOTO_CAPTURE_FAILED" not in cs
        assert not c.inspect_armed                                     # 출동당 한 번
    run(go())


def test_photo_lost_gives_up_and_climbs(settings):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, link = await setup(s, z=50.0)
        c.inspect_armed, c.mode = True, "hovering"
        photo = Photo(120, 100, 0.0)
        cam = asyncio.create_task(camera(c, b, photo))
        try:
            await wait_for(lambda: c.mode == "inspecting", 3)
            photo.visible = False
            await wait_for(lambda: c.mode == "hovering" and not c.busy, 10)
        finally:
            cam.cancel()
        assert "PHOTO_LOST" in codes(ev) and "INSPECT_DONE" not in codes(ev)
        assert not link.requests and b._vel == (0.0, 0.0, 0.0, 0.0)
    run(go())


def test_capture_timeout(settings):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, link = await setup(s, z=50.0, link=FakeLink(answer=False))
        c.inspect_armed, c.mode = True, "hovering"
        photo = Photo(103, 101, 0.0)
        cam = asyncio.create_task(camera(c, b, photo))
        try:
            await wait_for(lambda: c.mode == "inspecting", 3)
            await wait_for(lambda: c.mode == "hovering" and not c.busy, 25)
        finally:
            cam.cancel()
        assert link.requests and "PHOTO_CAPTURE_FAILED" in codes(ev) and "INSPECT_DONE" not in codes(ev)
    run(go())


def test_align_timeout(settings):
    async def go():
        s = inspect_settings(settings, align_timeout_s=0.5)
        b, c, ev, link = await setup(s, z=50.0)
        c.inspect_armed, c.mode = True, "hovering"
        photo = Photo(140, 100, 0.0)       # 멀어서 0.5초 안에 못 감
        cam = asyncio.create_task(camera(c, b, photo))
        try:
            await wait_for(lambda: c.mode == "inspecting", 3)
            await wait_for(lambda: c.mode == "hovering" and not c.busy, 10)
        finally:
            cam.cancel()
        assert "INSPECT_TIMEOUT" in codes(ev) and not link.requests
    run(go())


@pytest.mark.parametrize("name", ["stop", "land", "emergency"])
def test_stop_land_emergency_preempt_inspection(settings, name):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, link = await setup(s, z=50.0)
        c.inspect_armed, c.mode = True, "hovering"
        photo = Photo(130, 100, 0.0)
        cam = asyncio.create_task(camera(c, b, photo))
        try:
            await wait_for(lambda: c.mode == "inspecting", 3)
            await asyncio.sleep(0.3)
            extra = {"confirm": True} if name == "emergency" else {}
            assert (await c.handle_cmd(cmd("9", name, **extra)))["ok"]
            want = {"stop": "hovering", "land": "idle", "emergency": "emergency"}[name]
            await wait_for(lambda: c.mode == want and not c.busy, 10)
        finally:
            cam.cancel()
        assert b._vel == (0.0, 0.0, 0.0, 0.0) and not link.requests and not c.inspect_armed
    run(go())


def test_link_lost_lands_during_inspection(settings):
    async def go():
        s = inspect_settings(settings)
        b, c, ev, link = await setup(s, z=50.0)
        c.inspect_armed, c.mode = True, "hovering"
        photo = Photo(130, 100, 0.0)
        cam = asyncio.create_task(camera(c, b, photo))
        try:
            await wait_for(lambda: c.mode == "inspecting", 3)
            c.last_alive -= 100
            await c.watchdog_once()
            assert c.mode == "landing"
            await wait_for(lambda: c.mode == "idle" or not b.flying, 10)
        finally:
            cam.cancel()
        assert "LINK_LOST_LANDING" in codes(ev)
    run(go())


# ================================================================ HTTP: /vision/photo_rel, config, 사건

def test_photo_rel_endpoint_validation(settings):
    s = inspect_settings(settings)
    with TestClient(create_app(s, MockBackend(s))) as client:
        ok = {"forward_m": 0.1, "right_m": -0.02, "height_m": 0.5, "rel_yaw_deg": 10.0}
        r = client.post("/vision/photo_rel", json=ok)
        assert r.status_code == 200 and r.json() == {"ok": True, "trigger": False}
        ctrl = client.app.state.controller
        assert ctrl.photo_rel.fwd_cm == pytest.approx(10.0) and ctrl.photo_rel.map_xy is None
        r = client.post("/vision/photo_rel", json={**ok, "x_m": 0.5, "y_m": 0.6, "full_view": False})
        assert ctrl.photo_rel.map_xy == pytest.approx((50.0, 60.0)) and ctrl.photo_rel.full_view is False
        for bad, code in (({**ok, "height_m": None}, "BAD_REQUEST"),
                          ({**ok, "rel_yaw_deg": -90.0}, "BAD_REQUEST"),
                          ({**ok, "rel_yaw_deg": 95.0}, "BAD_REQUEST"),
                          ({**ok, "forward_m": 3.5}, "OUT_OF_BOUNDS"),
                          ({**ok, "height_m": 0.0}, "OUT_OF_BOUNDS"),
                          ([1, 2], "BAD_REQUEST")):
            r = client.post("/vision/photo_rel", json=bad)
            assert r.status_code == 400 and r.json()["error"] == code


def test_config_photo_slots_always_sent_v010(settings):
    """v0.10: 슬롯은 모드와 상관없이 늘 보내고, 앱이 slot 모드에서만 그린다 (v0.9에서는 border면 빈 목록)."""
    slots = [PhotoSlot(1, "S1", (40.0, 80.0), [(0, 0)] * 4)]
    for method, n in (("border", 1), ("slot", 1)):
        s = replace(settings, photo_slots=slots, incident=IncidentCfg(method=method))
        with TestClient(create_app(s, MockBackend(s))) as client, client.websocket_connect("/ws") as ws:
            cfg = json.loads(ws.receive_text())
            assert cfg["type"] == "config" and len(cfg["photo_slots"]) == n


def b64(data=JPEG):
    return base64.b64encode(data).decode()


def recv_until(ws, kind, n=50):
    for _ in range(n):
        m = json.loads(ws.receive_text())
        if m["type"] == kind:
            return m
    raise AssertionError(f"{kind} 안 옴")


def recv_event(ws, code, n=80):
    for _ in range(n):
        m = json.loads(ws.receive_text())
        if m["type"] == "event" and m["code"] == code:
            return m
    raise AssertionError(f"{code} 안 옴")


def test_capture_incident_without_position_gets_last_photo_position(settings):
    s = replace(settings, incident=IncidentCfg(method="border"))
    with TestClient(create_app(s, MockBackend(s))) as client:
        ok = {"forward_m": 0.0, "right_m": 0.0, "height_m": 0.5, "rel_yaw_deg": 0.0}
        client.post("/vision/photo_rel", json={**ok, "x_m": 0.458, "y_m": 0.896})
        client.post("/vision/photo_rel", json=ok)               # 낮아서 지도 위치 모름
        client.post("/vision/incident", json={"photo_jpeg_b64": b64(), "method": "border", "capture_id": "cap-1"})
        assert client.app.state.incidents.items()[0]["pos"] == {"x_cm": 45.8, "y_cm": 89.6}
        # 사진 위치를 잰 적이 없으면 드론 위치 (mock: home)
        c2 = replace(s)
    with TestClient(create_app(c2, MockBackend(c2))) as client:
        client.post("/vision/incident", json={"photo_jpeg_b64": b64(), "method": "border", "capture_id": "cap-1"})
        assert client.app.state.incidents.items()[0]["pos"] == {"x_cm": 153.2, "y_cm": 70.2}
        # capture_id가 없는 보고는 채우지 않는다
        client.post("/vision/incident", json={"photo_jpeg_b64": b64(), "method": "border"})
        assert client.app.state.incidents.items()[0]["pos"] is None


def test_capture_incidents_are_not_deduplicated(settings):
    s = replace(settings, incident=IncidentCfg(method="border"))
    with TestClient(create_app(s, MockBackend(s))) as client:
        body = {"photo_jpeg_b64": b64(), "method": "border", "x_m": 0.5, "y_m": 0.5, "mode": "tt_down"}
        assert client.post("/vision/incident", json={**body, "capture_id": "cap-1"}).json()["id"] == "inc-1"
        assert client.post("/vision/incident", json={**body, "capture_id": "cap-2"}).json()["id"] == "inc-2"
        r = client.post("/vision/incident", json=body)          # capture_id 없음 → 같은 자리면 중복
        assert r.json()["duplicate"] is True
        r = client.post("/vision/incident", json={**body, "capture_id": 5})
        assert r.status_code == 400 and r.json()["error"] == "BAD_REQUEST"


def test_detection_fake_flow_pending_then_update(settings, monkeypatch):
    s = replace(settings, incident=IncidentCfg(method="border", detect=True, detect_backend="fake"))
    monkeypatch.setattr(app_module, "make_detector", lambda cfg: det.FakeDetector(cfg, delay_s=0.05))
    with TestClient(create_app(s, MockBackend(s))) as client, client.websocket_connect("/ws") as ws:
        recv_until(ws, "state")
        r = client.post("/vision/incident", json={"photo_jpeg_b64": b64(), "method": "border", "capture_id": "cap-1",
                                                  "x_m": 0.468, "y_m": 0.891, "ts": 1763000000.4})
        assert r.json() == {"ok": True, "id": "inc-1"}
        m = recv_until(ws, "incident")["incident"]
        assert m["detection_status"] == "pending" and m["detection"] is None and m["capture_id"] == "cap-1"
        u = recv_until(ws, "incident_update")["incident"]
        assert u["id"] == "inc-1" and u["ts"] == 1763000000.4
        assert u["detection_status"] == "done" and u["detection"]["category"] == "fire"
        assert u["detection"]["model"] == "fake" and u["detection_error"] is None
        ev = recv_event(ws, "DETECT_DONE")
        assert ev["level"] == "warn" and "fire" in ev["message"]
        assert client.app.state.incidents.items()[0]["detection_status"] == "done"


def test_detection_failure_is_reported(settings, monkeypatch):
    class Broken:
        async def detect(self, photo, inc):
            raise det.DetectError("OpenAI API 키가 없습니다")
    s = replace(settings, incident=IncidentCfg(method="border", detect=True))
    monkeypatch.setattr(app_module, "make_detector", lambda cfg: Broken())
    with TestClient(create_app(s, MockBackend(s))) as client, client.websocket_connect("/ws") as ws:
        recv_until(ws, "state")
        client.post("/vision/incident", json={"photo_jpeg_b64": b64(), "method": "border"})
        u = recv_until(ws, "incident_update")["incident"]
        assert u["detection_status"] == "failed" and u["detection"] is None and "API 키" in u["detection_error"]
        assert "API 키" in recv_event(ws, "DETECT_FAILED")["message"]


def test_detect_off_status(settings):
    s = replace(settings, incident=IncidentCfg(method="border", detect=False))
    with TestClient(create_app(s, MockBackend(s))) as client, client.websocket_connect("/ws") as ws:
        recv_until(ws, "state")
        client.post("/vision/incident", json={"photo_jpeg_b64": b64()})
        assert recv_until(ws, "incident")["incident"]["detection_status"] == "off"


def test_capture_request_wakes_controller_via_http(settings):
    """vision 연결 프로그램이 capture_id로 보고하면 기다리던 미션이 깨어난다."""
    s = inspect_settings(settings)
    with TestClient(create_app(s, MockBackend(s))) as client:
        ctrl = client.app.state.controller

        async def wait_cap():
            fut = asyncio.get_running_loop().create_future()
            ctrl._capture_waiters["cap-7"] = fut
            return fut
        fut = client.portal.call(wait_cap)
        client.post("/vision/incident", json={"photo_jpeg_b64": b64(), "method": "border", "capture_id": "cap-7"})
        assert client.portal.call(lambda: asyncio.sleep(0, fut.done()))


# ================================================================ LLM 판별기 (조원 코드 이식)

def test_read_api_key_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    f = tmp_path / ".env"
    assert det.read_api_key(f) is None
    f.write_text('# 주석\nexport OPENAI_API_KEY="sk-test-123"\n', encoding="utf-8")
    assert det.read_api_key(f) == "sk-test-123"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
    assert det.read_api_key(f) == "sk-env"
    # 여러 파일: 앞의 것 우선, 없거나 비면 다음 파일
    monkeypatch.delenv("OPENAI_API_KEY")
    root = tmp_path / "root.env"
    root.write_text("OPENAI_API_KEY=sk-root\n", encoding="utf-8")
    assert det.read_api_key((tmp_path / "none.env", root)) == "sk-root"
    assert det.read_api_key((f, root)) == "sk-test-123"


def test_prompts_match_teammate_template():
    sp = det.system_prompt("Korean")
    assert sp.startswith("You are an incident triage assistant for the KAIST campus police.")
    assert 'Write "observations" and "description" in Korean.' in sp
    assert "  - high: Immediate danger to people or property. Dispatch now." in sp
    assert "fire, medical_emergency, unauthorized_access" in sp
    assert "may appear upside down" in sp           # 사진 위아래는 LLM이 판단 (2026-11-30)
    up = det.user_prompt("inc-3", "2026-11-30T10:00:00", "campus map (47, 89) cm")
    assert up == "Image ID: inc-3\nCaptured at: 2026-11-30T10:00:00\nLocation: campus map (47, 89) cm\n\nAssess the attached photo."
    schema = det.DETECTION_FORMAT["schema"]
    assert schema["additionalProperties"] is False
    assert list(schema["properties"])[:2] == ["observations", "image_quality"]


class FakeResponses:
    def __init__(self, text, status="completed"):
        self.text, self.status, self.calls = text, status, []

    def create(self, **kw):
        self.calls.append(kw)
        usage = SimpleNamespace(input_tokens=1000, output_tokens=200,
                                input_tokens_details=SimpleNamespace(cached_tokens=0),
                                output_tokens_details=SimpleNamespace(reasoning_tokens=50))
        return SimpleNamespace(status=self.status, output_text=self.text, usage=usage, incomplete_details=None)


GOOD = json.dumps({"observations": "연기", "image_quality": "good", "is_abnormal": True, "category": "fire",
                   "urgency": "high", "needs_human_review": False, "description": "불이 났습니다."})


def make_openai(tmp_path, text=GOOD, **cfg):
    d = det.OpenAIDetector(IncidentCfg(detect=True, **cfg), spend_log=tmp_path / "spend.csv", env_file=tmp_path / ".env")
    resp = FakeResponses(text)
    d._client = SimpleNamespace(responses=resp)
    return d, resp


def test_openai_detector_call_and_spend_log(tmp_path):
    d, resp = make_openai(tmp_path, llm_image_detail="high")
    out = asyncio.run(d.detect(JPEG, {"id": "inc-1", "ts": 1763000000.0, "pos": {"x_cm": 46.8, "y_cm": 89.1}}))
    assert out["category"] == "fire" and out["model"] == "gpt-6-luna" and out["urgency"] == "high"
    kw = resp.calls[0]
    assert kw["model"] == "gpt-6-luna" and kw["text"]["format"]["strict"] is True
    img = kw["input"][0]["content"][1]
    assert img["image_url"].startswith("data:image/jpeg;base64,") and img["detail"] == "high"
    assert "campus map (47, 89) cm" in kw["input"][0]["content"][0]["text"]
    # 비용: (1000 x 0.10 + 200 x 0.50) / 1e6 = 0.0002 USD
    assert det.total_spent(tmp_path / "spend.csv") == pytest.approx(0.0002)


def test_openai_detector_budget_and_bad_answer(tmp_path):
    d, resp = make_openai(tmp_path, llm_stop_at_usd=0.0001)
    asyncio.run(d.detect(JPEG, {"id": "inc-1"}))          # 0.0002 사용 → 상한 넘음
    with pytest.raises(det.DetectError, match="비용 상한"):
        asyncio.run(d.detect(JPEG, {"id": "inc-2"}))
    assert len(resp.calls) == 1
    d2, _ = make_openai(tmp_path / "b", text='{"oops": 1}')
    with pytest.raises(det.DetectError, match="형식"):
        asyncio.run(d2.detect(JPEG, {"id": "inc-3"}))


def test_openai_detector_without_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    d = det.OpenAIDetector(IncidentCfg(detect=True), spend_log=tmp_path / "s.csv", env_file=tmp_path / "none.env")
    with pytest.raises(det.DetectError, match="API 키"):
        asyncio.run(d.detect(JPEG, {"id": "inc-1"}))


def test_make_detector_and_summary():
    assert det.make_detector(IncidentCfg(detect=False)) is None
    assert isinstance(det.make_detector(IncidentCfg(detect=True, detect_backend="fake")), det.FakeDetector)
    assert isinstance(det.make_detector(IncidentCfg(detect=True)), det.OpenAIDetector)
    lv, msg = det.detection_summary({"is_abnormal": False, "needs_human_review": True, "description": "평범함"})
    assert lv == "info" and "이상 없음" in msg and "사람 확인" in msg
