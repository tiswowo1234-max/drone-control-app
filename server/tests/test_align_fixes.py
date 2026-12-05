"""2026-12-02 실물 mode 4 비행에서 나온 문제 두 가지의 재현 시험.

1. 태그 위치가 1.4초 끊기자 '잠깐 놓침'으로 기다리지 않고 곧바로 PHOTO_LOST (mode 4 관측이 오래된 값을 버림)
2. rc 3~7을 11초 보냈는데 TT가 안 움직여 사진이 5~8cm 앞에 머묾 → 하강 시작 범위(5cm)에 못 들어감
   → [real] rc_min(작은 rc를 최소값으로 키움), [inspect] descend_radius_cm(8), hold_radius_cm(1.5)
"""
import asyncio
import math
from dataclasses import replace

import pytest

from drone_server.backends.mock import MockBackend
from drone_server.backends.tello import TelloBackend
from drone_server.controller import Controller, PhotoRel
from drone_server.settings import IncidentCfg, InspectCfg, MockCfg, TagPhotoCfg, TelloCfg

from test_tag_photo import FakeLink, codes, cmd, m4_settings, setup, wait_for


def run(coro):
    return asyncio.run(coro)


# ================================================================ rc 최소값 (tello)

def _rc(cfg, fwd, right, up=0.0):
    b = TelloBackend.__new__(TelloBackend)   # _rc_values는 설정만 쓴다
    b.cfg = cfg
    return b._rc_values(fwd, right, up, 0.0)


def test_rc_min_scales_small_horizontal_keeping_direction():
    cfg = TelloCfg(rc_per_cm_s=1.0, rc_min=10)
    # 실물 로그 값: 앞 4, 오른쪽 -1 (rc 순서: 좌우, 앞뒤, 상하, 회전)
    lr, fb, ud, yaw = _rc(cfg, 4.0, -1.0)
    assert fb == 10 and lr in (-2, -3) and ud == 0 and yaw == 0
    # 상하는 따로
    assert _rc(cfg, 0.0, 0.0, -6.0) == (0, 0, -10, 0)
    # 0은 0 그대로 (멈춤 명령)
    assert _rc(cfg, 0.0, 0.0, 0.0) == (0, 0, 0, 0)
    # 이미 큰 값은 그대로
    assert _rc(cfg, 15.0, 0.0, 12.0) == (0, 15, 12, 0)
    # 끄면(0) 예전처럼
    assert _rc(TelloCfg(rc_min=0), 4.0, -1.0) == (-1, 4, 0, 0)


def test_settings_rc_min_real_only():
    from drone_server.settings import load_settings
    s = load_settings()
    assert s.real.rc_min == 10 and s.sim.rc_min == 0
    assert s.inspect.hold_radius_cm < s.inspect.center_tol_cm < s.inspect.descend_radius_cm


# ================================================================ 1. 잠깐 끊겨도 기다린다 (mode 4)

async def camera_with_gap(c, b, gap_after_s=1.5, gap_s=1.2, period=0.05):
    """태그로 잰 위치만 보낸다 (테두리 없음). 시작 gap_after_s 뒤 gap_s 동안 끊김 (실물 16:11:29.7~31.1 재현)."""
    t0 = asyncio.get_running_loop().time()
    while True:
        await asyncio.sleep(period)
        b.telemetry()
        el = asyncio.get_running_loop().time() - t0
        if gap_after_s <= el < gap_after_s + gap_s:
            continue
        t = b.truth
        if t.z_cm > 5:
            b.vision.submit(t.x_cm, t.y_cm, t.yaw_deg)


def test_mode4_short_tag_gap_is_coasted_not_lost(settings):
    async def go():
        s = m4_settings(settings)
        # settle_s를 길게 해 끊김이 정렬 도중에 오게 하고, 회전에서 coast_s(2초)보다 뒤(3초)에 끊기게 한다 (실물: 회전 11초 뒤 끊김)
        s = replace(s, inspect=replace(s.inspect, coast_s=2.0, lost_s=0.3, settle_s=3.0, align_timeout_s=30.0))
        b, c, ev, link = await setup(s, start=(153.0, 186.0))     # 사진 바로 옆에서 시작 (정렬 단계부터)
        cam = asyncio.create_task(camera_with_gap(c, b, gap_after_s=3.0, gap_s=1.2))
        try:
            assert (await c.handle_cmd(cmd("1", "photo_check")))["ok"]
            await wait_for(lambda: c.mode == "hovering" and not c.busy, 30)
        finally:
            cam.cancel()
        cs = codes(ev)
        assert "PHOTO_LOST" not in cs, cs
        assert cs[-1] == "INSPECT_DONE" and link.requests
    run(go())


def test_mode4_long_gap_still_gives_up(settings):
    async def go():
        s = m4_settings(settings)
        s = replace(s, inspect=replace(s.inspect, coast_s=0.8, lost_s=0.3))
        b, c, ev, link = await setup(s, start=(153.0, 186.0))
        cam = asyncio.create_task(camera_with_gap(c, b, gap_after_s=0.5, gap_s=60.0))
        try:
            await c.handle_cmd(cmd("1", "photo_check"))
            await wait_for(lambda: c.mode == "hovering" and not c.busy, 30)
        finally:
            cam.cancel()
        assert "PHOTO_LOST" in codes(ev) and not link.requests
    run(go())


# ================================================================ 2. 하강 범위·수평 정지 (mode 1 정렬 루프)

class StuckBackend(MockBackend):
    """작은 수평 속도에는 안 움직이는 드론 (실물 TT rc 3~7). 상하는 움직인다."""

    async def set_velocity(self, fwd_cm_s, right_cm_s, up_cm_s=0.0, yaw_deg_s=0.0):
        self.sent = getattr(self, "sent", [])
        self.sent.append((fwd_cm_s, right_cm_s, up_cm_s))
        await super().set_velocity(0.0, 0.0, up_cm_s, yaw_deg_s)


def test_descends_when_photo_stays_6cm_ahead(settings):
    """실물처럼 사진이 6cm 앞에서 안 줄어도(드론이 수평으로 못 감) 8cm 안이면 하강은 한다 (예전 5cm면 못 함)."""
    async def go():
        s = replace(m4_settings(settings, method="border"), mock=MockCfg(time_scale=1.0))
        b = StuckBackend(s)
        await b.connect()
        b.flying = True
        for p in (b.pose, b.truth):
            p.z_cm = 50.0
        c = Controller(s, b, None, vision_link=FakeLink())

        async def feed():
            while True:
                await asyncio.sleep(0.05)
                b.telemetry()
                await c.on_photo_relative(PhotoRel(6.0, -1.0, b.truth.z_cm, 0.0, True, None))
        f = asyncio.create_task(feed())
        try:
            c.photo_rel = PhotoRel(6.0, -1.0, 50.0, 0.0, True, None)
            r = asyncio.create_task(c._inspect_align(30.0, asyncio.get_running_loop().time() * 0 + __import__("time").monotonic()))
            await asyncio.sleep(2.0)
            r.cancel()
        finally:
            f.cancel()
        assert b.truth.z_cm < 45.0                     # 내려가고 있다
        assert any(up < 0 for _, _, up in b.sent)
    run(go())


def test_hold_radius_zero_horizontal_speed(settings):
    async def go():
        s = replace(m4_settings(settings, method="border"), mock=MockCfg(time_scale=1.0))
        b = StuckBackend(s)
        await b.connect()
        b.flying = True
        for p in (b.pose, b.truth):
            p.z_cm = 30.0
        c = Controller(s, b, None, vision_link=FakeLink())

        async def feed():
            while True:
                await asyncio.sleep(0.05)
                await c.on_photo_relative(PhotoRel(1.0, 0.5, 30.0, 0.0, True, None))   # 1.1cm < hold 1.5
        f = asyncio.create_task(feed())
        try:
            c.photo_rel = PhotoRel(1.0, 0.5, 30.0, 0.0, True, None)
            r = asyncio.create_task(c._inspect_align(30.0, __import__("time").monotonic()))
            await asyncio.sleep(0.6)
            r.cancel()
        finally:
            f.cancel()
        assert b.sent and all(fw == 0.0 and rt == 0.0 for fw, rt, _ in b.sent)
    run(go())
