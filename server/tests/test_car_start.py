"""드론 없이 차 경로 주행 (2026-11-30): 차를 출발 지점(정문)에 놓고 켜면 그 자리를 차 위치로 잡는다."""
import math
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from drone_server.app import create_app
from drone_server.backends.mock import MockBackend
from drone_server.car import CarTracker, MockCarLink
from drone_server.safety import SafetyError
from drone_server.settings import CarCfg, load_settings

START = dict(start_auto=True, start_cm=(153.2, 70.2), start_yaw_deg=330.0)


def cmd(cid, name, **kw):
    return {"type": "cmd", "id": cid, "cmd": name, **kw}


def recv_until(ws, pred, n=300):
    for _ in range(n):
        m = ws.receive_json()
        if pred(m):
            return m
    raise AssertionError("원하는 메시지 없음")


# ---------------------------------------------------------------- 위치 추적기

def test_first_status_at_origin_sets_start_position():
    t = CarTracker(CarCfg(**START))
    t.on_odom(3, -2, 0.5)                          # 켜진 자리 (엔코더 원점 근처)
    (x, y, yaw), src = t.pose()
    assert src == "odom" and (x, y) == pytest.approx((153.2, 70.2), abs=0.5) and yaw == pytest.approx(330.0, abs=0.1)
    assert t.anchor_kind == "start" and t.start_note[1] == "CAR_START_POSITION"
    for x in range(203, 1004, 200):                # 차 앞으로 1m (STATUS는 조금씩 옴) → 정문 길 방향(330°)으로 100cm
        t.on_odom(x, -2, 0.5)
    (x, y, _), _ = t.pose()
    a = math.radians(330)
    assert (x, y) == pytest.approx((153.2 + 100 * math.sin(a), 70.2 + 100 * math.cos(a)), abs=1.0)
    assert t.route_anchor() is t.anchor            # 드론 없이 경로 가능 (시간 제한 없음)


def test_car_already_moved_is_not_assumed_at_start():
    t = CarTracker(CarCfg(**START))
    t.on_odom(800, 0, 0)                           # 켜진 뒤 이미 80cm 움직임 → 정문에 있다고 보지 않음
    assert t.pose() == (None, None) and t.start_note[1] == "CAR_START_SKIPPED"
    with pytest.raises(SafetyError) as e:
        t.route_anchor()
    assert e.value.code == "CAR_NO_POSITION" and "출발 지점" in e.value.message


def test_only_once_per_server_run_and_off_by_default():
    t = CarTracker(CarCfg(**START))
    t.on_odom(0, 0, 0)
    t.on_odom(5000, 0, 0)                          # 차 재시작처럼 크게 바뀜 → 기준점 버림
    assert t.anchor is None
    t.on_odom(0, 0, 0)                             # 엔코더 0이어도 정문이라는 보장 없음 → 다시 안 잡음
    assert t.anchor is None
    off = CarTracker(CarCfg())                     # 기본값은 꺼짐
    off.on_odom(0, 0, 0)
    assert off.anchor is None and off.start_note is None


def test_drone_sighting_replaces_start_and_brings_back_age_limit():
    now = [0.0]
    t = CarTracker(CarCfg(**START, route_anchor_max_s=10), clock=lambda: now[0])
    t.on_odom(0, 0, 0)
    now[0] = 1000.0
    assert t.route_anchor() is t.anchor            # 정문 기준점은 시간 제한 없음 (start_anchor_max_s = 0)
    t.on_vision(150, 80, 0)                        # 드론이 봄 → 더 정확한 기준점
    assert t.anchor_kind == "vision"
    now[0] = 1011.0
    with pytest.raises(SafetyError) as e:
        t.route_anchor()
    assert e.value.code == "CAR_POSITION_OLD"


def test_start_anchor_age_limit_when_set():
    now = [0.0]
    t = CarTracker(CarCfg(**START, start_anchor_max_s=60), clock=lambda: now[0])
    t.on_odom(0, 0, 0)
    now[0] = 61.0
    with pytest.raises(SafetyError) as e:
        t.route_anchor()
    assert e.value.code == "CAR_POSITION_OLD" and "출발 지점" in e.value.message


# ---------------------------------------------------------------- 서버 + 가짜 차 (드론 인식 없음)

def test_route_without_drone(settings):
    cfg = CarCfg(mode="mock", mock_start_cm=(153.2, 70.2), mock_start_yaw_deg=330.0, **START)
    s = replace(settings, car=cfg)
    car = MockCarLink(cfg, time_scale=10.0, slip=1.0)
    app = create_app(s, MockBackend(s), car)
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        recv_until(ws, lambda m: m["type"] == "event" and m["code"] == "CAR_START_POSITION")
        st = recv_until(ws, lambda m: m["type"] == "state" and m["car"]["pos_source"] == "odom")
        assert st["car"]["pos"]["x_cm"] == pytest.approx(153.2, abs=1)
        target = [[140, 100], [120, 120]]
        ws.send_json(cmd("c1", "car_route", points_cm=target, speed_mm_s=100))
        a = recv_until(ws, lambda m: m["type"] == "ack")
        assert a["ok"], a                          # 드론이 차를 본 적 없어도 출발
        recv_until(ws, lambda m: m["type"] == "event" and m["code"] == "CAR_ROUTE_DONE", n=600)
        tx, ty, _ = car.truth_map()
        assert math.hypot(tx - 120, ty - 120) < 5.0  # 실제로 마지막 점에 도착


def test_settings_file_enables_start_at_main_gate():
    c = load_settings().car
    assert c.start_auto is True and c.start_cm == pytest.approx((153.2, 70.2))
    # (2026-12-05) 가짜 차는 시연 출발점([demo] car_start_cm, 정문 뒤 50cm)에서 시작 — 방향은 정문 길 방향 그대로
    assert c.mock_start_cm == pytest.approx(load_settings().demo.car_start_cm) and c.mock_start_yaw_deg == pytest.approx(c.start_yaw_deg)
