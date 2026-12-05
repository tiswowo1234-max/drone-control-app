"""(2026-12-05 사용자 결정) 하강·회전·정밀 정렬 없이 비행 고도에서 촬영: [inspect] align_before_capture = false.

12-05 실물: 2.5cm 안에 1초 머물기를 못 해 ±10cm로 33초 진동하다 INSPECT_TIMEOUT
→ 멈춤 → 사진 쪽으로 가볍게 다가가기(중심이 nudge_tol_cm 안에 한 번 들어오면 끝) → 촬영 요청.
"""
import asyncio
import math
from dataclasses import replace

import pytest

from drone_server.controller import PhotoRel

from test_tag_photo import camera, cmd, codes, m4_settings, setup, wait_for


def run(coro):
    return asyncio.run(coro)


def at_alt(settings, method="tag_photo", **kw):
    s = m4_settings(settings, method=method)
    opts = {"align_before_capture": False, "nudge_tol_cm": 6.0, "nudge_timeout_s": 4.0, **kw}
    return replace(s, inspect=replace(s.inspect, **opts))


def test_settings_toml_capture_at_flight_alt():
    from drone_server.settings import load_settings
    s = load_settings()
    assert s.inspect.align_before_capture is False
    assert s.inspect.nudge_tol_cm == 6.0 and s.inspect.capture_timeout_s == 8.0


@pytest.mark.parametrize("border", ["real", None])
def test_mode4_captures_at_flight_altitude_without_descent(settings, border):
    async def go():
        s = at_alt(settings)
        b, c, ev, link = await setup(s, start=(120.0, 150.0))
        geo = c.tag_photo_geo
        yaw0 = b.truth.yaw_deg
        cam = asyncio.create_task(camera(c, b, geo, border))
        try:
            assert (await c.handle_cmd(cmd("1", "photo_check")))["ok"]
            await wait_for(lambda: link.requests)
            t = b.truth
            assert t.z_cm == pytest.approx(50.0, abs=4.0)                       # 내려가지 않음
            cx, cy = geo["center_cm"]
            assert math.hypot(t.x_cm - cx, t.y_cm - cy) <= 6.0 + 3.0            # 중심 근처(다가가기 6cm)
            assert t.yaw_deg == pytest.approx(yaw0, abs=1.0)                     # 회전하지 않음
            assert link.requests[0][1]["center_m"] == pytest.approx([cx / 100, cy / 100], abs=1e-3)
            await wait_for(lambda: c.mode == "hovering" and not c.busy)
        finally:
            cam.cancel()
        cs = codes(ev)
        assert cs[0] == "PHOTO_CHECK_START" and cs[-1] == "INSPECT_DONE"
        assert "INSPECT_TIMEOUT" not in cs and "PHOTO_LOST" not in cs
    run(go())


def test_mode1_found_stops_and_captures_at_altitude(settings):
    async def go():
        s = at_alt(settings, method="border")
        b, c, ev, link = await setup(s, start=(100.0, 100.0))
        await c.handle_cmd(cmd("1", "goto", x_cm=220, y_cm=100))
        await wait_for(lambda: b.truth.x_cm > 110)
        px, py = b.truth.x_cm + 15, b.truth.y_cm - 8

        async def cam():
            while True:
                await asyncio.sleep(0.05)
                b.telemetry()
                t = b.truth
                dx, dy = px - t.x_cm, py - t.y_cm
                r = math.radians(t.yaw_deg)
                if abs(dx) < 40 and abs(dy) < 30:
                    await c.on_photo_relative(PhotoRel(dx * math.sin(r) + dy * math.cos(r),
                                                       dx * math.cos(r) - dy * math.sin(r), t.z_cm, 20.0, True, None))
        task = asyncio.create_task(cam())
        try:
            await wait_for(lambda: c.mode == "inspecting", 5)
            await wait_for(lambda: link.requests, 10)
            assert b.truth.z_cm == pytest.approx(50.0, abs=4.0)
            await wait_for(lambda: c.mode == "hovering" and not c.busy)
        finally:
            task.cancel()
        cs = codes(ev)
        assert "PHOTO_FOUND" in cs and cs[-1] == "INSPECT_DONE"
    run(go())


def test_nudge_timeout_still_requests_capture(settings):
    """다가가기를 시간 안에 못 끝내도(관측이 없거나 멀어도) 그 자리에서 촬영은 요청한다."""
    async def go():
        s = at_alt(settings, nudge_timeout_s=0.5)
        b, c, ev, link = await setup(s, start=(150.0, 180.0))
        # 카메라 없음: 다가갈 기준이 없음 → 시간이 지나면 그대로 촬영 요청
        assert (await c.handle_cmd(cmd("1", "photo_check")))["ok"]
        await wait_for(lambda: link.requests, 10)
        await wait_for(lambda: c.mode == "hovering" and not c.busy)
        assert codes(ev)[-1] == "INSPECT_DONE"
    run(go())


@pytest.mark.parametrize("name,want", [("stop", "hovering"), ("land", "idle")])
def test_stop_land_preempt_capture_at_alt(settings, name, want):
    async def go():
        s = at_alt(settings, nudge_timeout_s=30.0, nudge_tol_cm=0.01)   # 다가가기가 안 끝나게
        b, c, ev, link = await setup(s, start=(120.0, 150.0))
        real_move = b.move_to

        async def short_move(x, y, z):          # 실물처럼 목표에서 비켜 도착 (모의 드론은 정확히 도착함)
            await real_move(x - 15.0, y, z)
        b.move_to = short_move
        cam = asyncio.create_task(camera(c, b, c.tag_photo_geo, "real"))
        try:
            await c.handle_cmd(cmd("1", "photo_check"))
            await asyncio.sleep(1.0)
            assert (await c.handle_cmd(cmd("2", name)))["ok"]
            await wait_for(lambda: c.mode == want and not c.busy)
        finally:
            cam.cancel()
        assert b._vel == (0.0, 0.0, 0.0, 0.0) and not link.requests
    run(go())
