"""사건 경보 모드 3가지 (API v0.10 15장): border(mode 1) / slot(mode 2) / tag(mode 3)."""
import asyncio
import base64
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from drone_server import app as app_module
from drone_server import detector as det
from drone_server.app import create_app
from drone_server.backends.mock import MockBackend
from drone_server.controller import Controller
from drone_server.settings import IncidentCfg, InspectCfg, PhotoSlot

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64 + b"\xff\xd9"


def b64():
    return base64.b64encode(JPEG).decode()


def cmd(cid, name, **kw):
    return {"type": "cmd", "id": cid, "cmd": name, **kw}


def mode_settings(settings, method="border", **inc):
    return replace(settings, incident=IncidentCfg(method=method, **inc), inspect=InspectCfg(enabled=True))


def recv_until(ws, kind, n=80):
    for _ in range(n):
        m = json.loads(ws.receive_text())
        if m["type"] == kind:
            return m
    raise AssertionError(f"{kind} 안 옴")


def recv_event(ws, code, n=120):
    for _ in range(n):
        m = json.loads(ws.receive_text())
        if m["type"] == "event" and m["code"] == code:
            return m
    raise AssertionError(f"{code} 안 옴")


def tag_report(client, tag_id, **kw):
    body = {"photo_jpeg_b64": b64(), "method": "tag", "tag_id": tag_id, "x_m": 0.208, "y_m": 2.414, "mode": "tt_down"}
    body.update(kw)
    return client.post("/vision/incident", json=body)


# ================================================================ 모드 전환 명령

def test_set_incident_mode_command_rules(settings):
    async def go():
        s = mode_settings(settings)
        b = MockBackend(s)
        await b.connect()
        c = Controller(s, b)
        assert c.incident_mode == "border" and c.state_message()["incident_mode"] == "border"
        for m in ("slot", "tag", "border"):
            assert (await c.handle_cmd(cmd("1", "set_incident_mode", mode=m)))["ok"]
            assert c.incident_mode == m and c.state_message()["incident_mode"] == m
        for bad in ("photo_finder", "x", None):
            assert (await c.handle_cmd(cmd("2", "set_incident_mode", mode=bad)))["error"] == "BAD_REQUEST"
        # 이동 중에는 BUSY
        assert (await c.handle_cmd(cmd("3", "goto", x_cm=200, y_cm=200)))["ok"]
        ack = await c.handle_cmd(cmd("4", "set_incident_mode", mode="tag"))
        assert ack["error"] == "BUSY" and c.incident_mode == "border"
        await c.handle_cmd(cmd("5", "land"))
        await c.shutdown()
    asyncio.run(go())


def test_switch_disarms_border_and_clears_alerted_tags(settings):
    async def go():
        s = mode_settings(settings)
        b = MockBackend(s)
        await b.connect()
        c = Controller(s, b)
        b.flying = True
        await c.handle_cmd(cmd("1", "goto", x_cm=200, y_cm=200))
        assert c.inspect_armed is True                       # border: 출동하면 감지 켬
        await c.handle_cmd(cmd("2", "stop"))
        await c.handle_cmd(cmd("3", "set_incident_mode", mode="tag"))
        c.alerted_tags[4] = "inc-1"
        await c.handle_cmd(cmd("4", "goto", x_cm=200, y_cm=200))
        assert c.inspect_armed is False                      # slot·tag 모드에서는 사진 확인 안 함
        await c.handle_cmd(cmd("5", "stop"))
        await c.handle_cmd(cmd("6", "set_incident_mode", mode="tag"))
        assert c.alerted_tags == {4: "inc-1"}                # 같은 모드를 다시 고르면 그대로 (vision과 같은 규칙)
        await c.handle_cmd(cmd("7", "set_incident_mode", mode="slot"))
        await c.handle_cmd(cmd("8", "set_incident_mode", mode="tag"))
        assert c.alerted_tags == {}                          # 다른 모드를 거쳐 돌아오면 초기화
        await c.shutdown()
    asyncio.run(go())


def test_mode_over_ws_reaches_state_and_bridge(settings):
    s = mode_settings(settings)
    with TestClient(create_app(s, MockBackend(s))) as client, client.websocket_connect("/vision/video") as bridge:
        msgs = [json.loads(bridge.receive_text()) for _ in range(2)]
        assert {"type": "vision_mode", "mode": "tt_down"} in msgs
        assert {"type": "incident_mode", "mode": "border", "alert_tag_ids": [0, 4, 16, 19]} in msgs
        with client.websocket_connect("/ws") as ws:
            cfg = json.loads(ws.receive_text())
            assert cfg["incident_modes"] == ["border", "slot", "tag", "tag_photo"]
            assert cfg["alert_tags"][0] == {"id": 0, "x_cm": 20.8, "y_cm": 241.4}   # 조원 태그 지도 위치
            ws.send_text(json.dumps(cmd("m1", "set_incident_mode", mode="tag")))
            assert recv_until(ws, "ack")["ok"] is True
            assert recv_until(ws, "state")["incident_mode"] == "tag"
        for _ in range(50):
            m = json.loads(bridge.receive_text())
            if m["type"] == "incident_mode":
                assert m == {"type": "incident_mode", "mode": "tag", "alert_tag_ids": [0, 4, 16, 19]}
                break
        else:
            raise AssertionError("incident_mode 안 옴")


def test_config_alert_tag_without_map_position(settings):
    s = mode_settings(settings, alert_tag_ids=(4, 999))
    with TestClient(create_app(s, MockBackend(s))) as client, client.websocket_connect("/ws") as ws:
        cfg = json.loads(ws.receive_text())
        assert cfg["alert_tags"][1] == {"id": 999, "x_cm": None, "y_cm": None}


# ================================================================ mode 3: 경보 태그

def test_tag_alert_flow_stops_drone_once_per_tag(settings):
    s = mode_settings(settings, method="tag")
    b = MockBackend(s)
    with TestClient(create_app(s, b)) as client, client.websocket_connect("/ws") as ws:
        recv_until(ws, "state")
        ctrl = client.app.state.controller
        ws.send_text(json.dumps(cmd("g1", "goto", x_cm=200, y_cm=200)))
        assert recv_until(ws, "ack")["ok"]
        for _ in range(200):
            if ctrl.mode == "moving":
                break
            client.portal.call(asyncio.sleep, 0.02)
        assert ctrl.mode == "moving"
        r = tag_report(client, 4)
        assert r.status_code == 200 and r.json() == {"ok": True, "id": "inc-1"}
        inc = recv_until(ws, "incident")["incident"]
        assert inc["method"] == "tag" and inc["tag_id"] == 4 and inc["detection_status"] == "off"
        ev = recv_event(ws, "TAG_ALERT")
        assert ev["level"] == "warn" and "4번" in ev["message"] and "멈추고" in ev["message"]
        assert ctrl.mode == "hovering" and ctrl.target is None
        # 같은 태그는 다시 알리지 않고 멈추게 하지도 않는다
        assert tag_report(client, 4).json() == {"ok": True, "id": "inc-1", "duplicate": True}
        # 다른 경보 태그는 알린다 (호버링 중이면 그대로)
        assert tag_report(client, 16).json()["id"] == "inc-2"
        assert "16번" in recv_event(ws, "TAG_ALERT")["message"]
        # 경보 태그가 아닌 번호 / tag_id 없음
        assert tag_report(client, 5).status_code == 400
        assert tag_report(client, None).status_code == 400


def test_tag_report_ignored_in_other_modes(settings):
    s = mode_settings(settings, method="border")
    with TestClient(create_app(s, MockBackend(s))) as client:
        assert tag_report(client, 4).json() == {"ok": True, "ignored": "MODE"}
        assert len(client.app.state.incidents) == 0


@pytest.mark.parametrize("mode,stops", [("taking_off", False), ("inspecting", False), ("returning", True),
                                        ("following", True), ("landing", False)])
def test_tag_alert_stop_only_in_some_modes(settings, mode, stops):
    async def go():
        s = mode_settings(settings, method="tag")
        b = MockBackend(s)
        await b.connect()
        b.flying = True
        c = Controller(s, b)
        c.mode = mode
        assert await c.on_tag_alert(4) is stops
        assert c.mode == ("hovering" if stops else mode)
        await c.shutdown()
    asyncio.run(go())


def test_tag_alert_on_ground_does_not_stop(settings):
    async def go():
        s = mode_settings(settings, method="tag")
        b = MockBackend(s)
        await b.connect()
        c = Controller(s, b)
        c.mode = "moving"   # 착지 상태라고 알고 있으면 멈출 일이 없다
        assert await c.on_tag_alert(4) is False
    asyncio.run(go())


# ================================================================ LLM은 mode 1만

def test_llm_only_for_border_incidents(settings, monkeypatch):
    monkeypatch.setattr(app_module, "make_detector", lambda cfg: det.FakeDetector(cfg, delay_s=0.0))
    slots = [PhotoSlot(4, "S4", (46.8, 89.1), [(0, 0)] * 4)]
    for method, body, want in (
            ("slot", {"method": "slot", "slot": 4, "place": "S4"}, "off"),
            ("tag", {"method": "tag", "tag_id": 0}, "off"),
            ("border", {"method": "border", "capture_id": "cap-1"}, "pending")):
        s = replace(mode_settings(settings, method=method, detect=True, detect_backend="fake"), photo_slots=slots)
        with TestClient(create_app(s, MockBackend(s))) as client, client.websocket_connect("/ws") as ws:
            recv_until(ws, "state")
            assert client.post("/vision/incident", json={"photo_jpeg_b64": b64(), **body}).json()["ok"]
            assert recv_until(ws, "incident")["incident"]["detection_status"] == want


def test_settings_toml_modes():
    from drone_server.settings import load_settings
    s = load_settings()
    assert s.incident.method == "border" and s.incident.alert_tag_ids == (0, 4, 16, 19)
    assert 37 not in s.incident.alert_tag_ids        # 이륙 정렬 태그는 경보 태그로 쓰지 않는다
