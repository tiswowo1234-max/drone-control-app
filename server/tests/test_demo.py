"""차 따라가기 시연 시퀀스 (api.md 17장, cmd demo_start).

가짜 드론(mock 4배속) + 가짜 차(MockCarLink 4배속) + 가짜 카메라(드론·차 참값으로 드론 기준 차 위치, 화면 안일 때만).
드론: 이륙 → 대로 위 대기 → 차 출발 → 차가 화면에 들어오면 자동 따라가기 → 차 경로 끝 + end_hold_s 뒤 호버링."""
import asyncio
import math
from dataclasses import replace

import pytest

from drone_server.backends.mock import MockBackend
from drone_server.car import CarController, MockCarLink
from drone_server.controller import Controller
from drone_server.settings import CarCfg, DemoCfg, FollowCfg, MockCfg, load_settings


def run(coro):
    return asyncio.run(coro)


def cmd(cid, name, **kw):
    return {"type": "cmd", "id": cid, "cmd": name, **kw}


def codes(events):
    return [e["code"] for e in events if e.get("type") == "event"]


DEMO = DemoCfg()   # 설정 파일과 같은 기본값: 출발 (178.2, 26.9) → (103.2, 156.8) → 왼쪽 → (51.2, 126.8), 드론 (138.2, 96.2)


def demo_settings(settings, **demo_kw):
    lim = replace(settings.limits, max_radius_cm=250.0, default_alt_cm=50.0, min_alt_cm=30.0)
    car = CarCfg(mode="mock", mock_start_cm=DEMO.car_start_cm, mock_start_yaw_deg=DEMO.car_start_yaw_deg,
                 start_auto=False, start_anchor_max_s=0.0)
    return replace(settings, limits=lim, mock=MockCfg(time_scale=4.0), car=car,
                   follow=FollowCfg(gain_per_s=2.0), demo=replace(DEMO, hover_settle_s=0.3, end_hold_s=0.5, **demo_kw))


async def setup(s):
    events = []

    async def emit(m):
        events.append(m)

    b = MockBackend(s)
    await b.connect()
    link = MockCarLink(s.car, time_scale=4.0, slip=1.0)
    car = CarController(s, link, emit)
    car.start()
    c = Controller(s, b, emit)
    c.car = car
    for _ in range(100):                 # 차 연결·첫 STATUS
        if link.connected and car.tracker.odom is not None:
            break
        await asyncio.sleep(0.02)
    return b, c, car, link, events


async def camera(c, b, link, period=0.05):
    """드론 하단 카메라(50cm, 화면 약 77x58cm, 앞뒤 축이 화면 가로)에 차가 들어오면 드론 기준 위치를 넣는다."""
    while True:
        await asyncio.sleep(period)
        b.telemetry()
        if not b.flying:
            continue
        t = b.truth
        x, y, yaw = link.truth_map()
        dx, dy = x - t.x_cm, y - t.y_cm
        r = math.radians(t.yaw_deg)
        fwd = dx * math.sin(r) + dy * math.cos(r)
        right = dx * math.cos(r) - dy * math.sin(r)
        if abs(fwd) < 35 and abs(right) < 26:
            c.on_ugv_relative(fwd, right, (yaw - t.yaw_deg + 180) % 360 - 180)


async def wait_for(pred, timeout=40.0):
    t_end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > t_end:
            raise AssertionError("시간 초과")
        await asyncio.sleep(0.05)


def test_full_demo_sequence(settings):
    async def go():
        s = demo_settings(settings)
        b, c, car, link, ev = await setup(s)
        cam = asyncio.create_task(camera(c, b, link))
        along = []   # 차 진행 방향(330°)으로 본 드론 위치 (대기 자리 기준, + = 차가 가는 쪽)

        async def track():
            r = math.radians(s.demo.car_start_yaw_deg)
            hx, hy = s.demo.drone_hover_cm
            while True:
                if "DEMO_CAR_STARTED" in codes(ev) and "CAR_ROUTE_DONE" not in codes(ev):
                    along.append((b.truth.x_cm - hx) * math.sin(r) + (b.truth.y_cm - hy) * math.cos(r))
                await asyncio.sleep(0.05)
        tr = asyncio.create_task(track())
        try:
            assert (await c.handle_cmd(cmd("1", "demo_start")))["ok"]
            await wait_for(lambda: "DEMO_CAR_STARTED" in codes(ev))
            # 차가 출발할 때 드론은 대로 위 대기 자리에 떠 있다
            hx, hy = s.demo.drone_hover_cm
            assert math.hypot(b.truth.x_cm - hx, b.truth.y_cm - hy) < 10 and b.flying
            await wait_for(lambda: "DEMO_FOLLOW" in codes(ev))
            assert c.mode == "following"
            # 차가 드론 밑을 지나 앞쪽 follow_when_ahead_cm 이상 나온 뒤에야 따라가기 시작 (2026-12-05 실물 UGV_LOST)
            assert c.ugv_rel[0] >= s.demo.follow_when_ahead_cm
            await wait_for(lambda: "DEMO_DONE" in codes(ev))
            await wait_for(lambda: not c.busy)
        finally:
            cam.cancel()
            tr.cancel()
            await car.shutdown()
        assert along and min(along) > -3.0          # 드론이 차 쪽(뒤)으로 되돌아가지 않음 — 앞으로만 쫓아감
        cs = codes(ev)
        order = [cs.index(k) for k in ("DEMO_START", "DEMO_CAR_STARTED", "DEMO_FOLLOW", "FOLLOW_START", "CAR_ROUTE_DONE", "DEMO_DONE")]
        assert order == sorted(order), cs
        assert "DEMO_FAILED" not in cs and "UGV_LOST" not in cs
        tx, ty, _ = link.truth_map()
        assert math.hypot(tx - 51.2, ty - 126.8) < 6.0                    # 차가 경로 끝(왼쪽으로 꺾은 뒤)에 도착
        assert math.hypot(b.truth.x_cm - tx, b.truth.y_cm - ty) < 25.0    # 드론이 차 근처(뒤)에 떠 있다
        assert c.mode == "hovering" and b._vel == (0.0, 0.0, 0.0, 0.0)
    run(go())


def test_demo_fails_and_stops_car_when_drone_never_sees_it(settings):
    async def go():
        s = demo_settings(settings, detect_timeout_s=1.0)
        b, c, car, link, ev = await setup(s)
        try:
            assert (await c.handle_cmd(cmd("1", "demo_start")))["ok"]     # 카메라 없음
            await wait_for(lambda: "DEMO_FAILED" in codes(ev))
            await wait_for(lambda: not c.busy)
            await asyncio.sleep(0.3)
        finally:
            await car.shutdown()
        assert car.route_map is None and not link.running                  # 차도 멈춤
        assert c.mode == "hovering"
    run(go())


@pytest.mark.parametrize("name,want", [("stop", "hovering"), ("land", "idle")])
def test_stop_or_land_during_demo_stops_car(settings, name, want):
    async def go():
        s = demo_settings(settings, detect_timeout_s=30.0)
        b, c, car, link, ev = await setup(s)
        try:
            await c.handle_cmd(cmd("1", "demo_start"))
            await wait_for(lambda: "DEMO_CAR_STARTED" in codes(ev))
            assert (await c.handle_cmd(cmd("2", name)))["ok"]
            await wait_for(lambda: c.mode == want and not c.busy)
            await asyncio.sleep(0.3)
        finally:
            await car.shutdown()
        assert car.route_map is None and not link.running
    run(go())


def test_demo_start_rejections(settings):
    async def go():
        s = demo_settings(settings)
        b = MockBackend(s)
        await b.connect()
        c = Controller(s, b)
        ack = await c.handle_cmd(cmd("1", "demo_start"))
        assert ack["error"] == "BAD_REQUEST"                               # 차 기능 없음
        b2, c2, car, link, ev = await setup(s)
        try:
            link.connected = False
            assert (await c2.handle_cmd(cmd("2", "demo_start")))["error"] == "CAR_NOT_CONNECTED"
            link.connected = True
            b2.flying = True
            c2.mode = "moving"
            assert (await c2.handle_cmd(cmd("3", "demo_start")))["error"] == "BUSY"
        finally:
            await car.shutdown()
    run(go())


def test_settings_toml_demo():
    s = load_settings()
    d = s.demo
    assert d.car_start_cm == pytest.approx((178.2, 26.9)) and d.car_start_yaw_deg == 330.0
    # 출발점에서 330° 방향으로 1.5m = 첫 경로점, 거기서 왼쪽 90°(240°)로 60cm = 끝점
    a = math.radians(330.0)
    p1 = (d.car_start_cm[0] + 150 * math.sin(a), d.car_start_cm[1] + 150 * math.cos(a))
    b = math.radians(240.0)
    p2 = (p1[0] + 60 * math.sin(b), p1[1] + 60 * math.cos(b))
    assert d.car_route_cm[0] == pytest.approx(p1, abs=0.2) and d.car_route_cm[1] == pytest.approx(p2, abs=0.2)
    # 드론 대기 자리는 직진 경로 위
    hx, hy = d.drone_hover_cm
    t = ((hx - d.car_start_cm[0]) * math.sin(a) + (hy - d.car_start_cm[1]) * math.cos(a))
    off = abs((hx - d.car_start_cm[0]) * math.cos(a) - (hy - d.car_start_cm[1]) * math.sin(a))
    assert 0 < t < 150 and off < 1.0
    assert s.car.mock_start_cm == pytest.approx(d.car_start_cm)
