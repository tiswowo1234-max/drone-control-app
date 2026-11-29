"""차 블루투스 도우미 프로세스 연결 (HelperCarLink, Mac 기본) — 블루투스 없이 가짜 도우미로 주고받기를 시험한다."""
import asyncio
import json
import sys
from dataclasses import replace

import pytest

from drone_server import car as carmod
from drone_server.car import BleCarLink, CarLinkError, HelperCarLink, make_car_link
from drone_server.settings import CarCfg

# 도우미와 같은 약속으로 말하는 가짜: cfg를 받으면 연결됨 → STATUS 한 줄, send에는 ok(단 "FAIL"이면 실패), close면 끝
FAKE = r'''
import json, sys
def out(o): sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
for raw in sys.stdin:
    m = json.loads(raw)
    if m["t"] == "cfg":
        out({"t": "log", "level": "INFO", "msg": "fake helper got " + m["ble_name"]})
        out({"t": "status", "connected": True, "message": "연결됨: fake"})
        out({"t": "line", "line": '{"type":"STATUS","state":"READY","x_mm":0,"y_mm":0,"theta_deg":0}'})
    elif m["t"] == "send":
        if "FAIL" in m["line"]:
            out({"t": "sent", "id": m["id"], "ok": False, "error": "BLE 전송 실패: fake"})
        else:
            out({"t": "line", "line": "echo " + m["line"]})
            out({"t": "sent", "id": m["id"], "ok": True})
    elif m["t"] == "close":
        break
'''


def fake_link(tmp_path, code=FAKE):
    f = tmp_path / "fake_helper.py"
    f.write_text(code, encoding="utf-8")
    return HelperCarLink(CarCfg(mode="ble", ble_name="PoliceCar-XIAO"), argv=[sys.executable, str(f)])


async def wait_for(pred, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("시간 초과")


def test_helper_link_roundtrip(tmp_path):
    async def go():
        link = fake_link(tmp_path)
        lines = []
        task = asyncio.create_task(link.run(lines.append))
        try:
            await wait_for(lambda: link.connected and lines)
            assert link.message == "연결됨: fake"
            assert json.loads(lines[0])["type"] == "STATUS"
            await link.send_line('{"cmd":"STOP"}')
            await wait_for(lambda: 'echo {"cmd":"STOP"}' in lines)
            with pytest.raises(CarLinkError, match="fake"):
                await link.send_line("FAIL")
            await link.close()
            await wait_for(lambda: not link.connected)
        finally:
            task.cancel()
    asyncio.run(go())


def test_helper_crash_marks_disconnected_and_restarts(tmp_path, monkeypatch):
    monkeypatch.setattr(carmod, "RECONNECT_S", 0.1)
    crash = FAKE.replace('elif m["t"] == "close":', 'elif m["t"] == "never":') + "\nraise SystemExit(3)\n"
    async def go():
        link = fake_link(tmp_path, crash)
        starts = []
        orig = asyncio.create_subprocess_exec

        async def counting(*a, **kw):
            starts.append(1)
            return await orig(*a, **kw)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", counting)
        task = asyncio.create_task(link.run(lambda _l: None))
        try:
            await wait_for(lambda: link.connected)
            link.proc.stdin.close()            # 도우미가 입력 끝을 보고 죽는다
            await wait_for(lambda: len(starts) >= 2)   # 다시 띄움
            with pytest.raises(CarLinkError):
                await HelperCarLink(link.cfg).send_line("x")   # 연결 안 된 링크는 바로 거부
        finally:
            task.cancel()
            await link.close()
    asyncio.run(go())


def test_helper_module_imports_without_touching_bluetooth():
    # 도우미 모듈은 불러오기만 해서는 블루투스를 쓰지 않는다 (bleak는 연결할 때 BleCarLink.run 안에서만)
    import drone_server.car_ble_helper as h
    cfg = h.cfg_from_json({"mode": "ble", "ble_name": "X", "mock_start_cm": [1, 2], "unknown": 5})
    assert cfg.ble_name == "X" and cfg.mock_start_cm == (1, 2)


@pytest.mark.parametrize("how,platform,want", [
    ("auto", "darwin", HelperCarLink), ("auto", "win32", BleCarLink), ("auto", "linux", BleCarLink),
    ("separate", "win32", HelperCarLink), ("same", "darwin", BleCarLink)])
def test_make_car_link_choice(settings, monkeypatch, how, platform, want):
    monkeypatch.setattr(carmod.sys, "platform", platform)
    s = replace(settings, car=CarCfg(mode="ble", ble_process=how))
    assert type(make_car_link(s)) is want


def test_server_process_never_imports_bleak():
    # 서버(car 모듈)를 불러와도 bleak는 불러오지 않는다 — 블루투스 권한 문제로 서버가 강제 종료되지 않게
    import subprocess
    code = ("import sys; sys.path.insert(0, '.'); import drone_server.app, drone_server.car; "
            "print('bleak' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_real_helper_main_with_stub_bluetooth(tmp_path):
    """car_ble_helper.main()의 약속(cfg → status/line, send → sent, close → STOP 후 끝)을 블루투스만 가짜로 바꿔 확인."""
    import subprocess
    stub = tmp_path / "run_helper.py"
    stub.write_text(r'''
import asyncio, sys
sys.path.insert(0, ".")
import drone_server.car_ble_helper as h

class StubLink:
    def __init__(self, cfg):
        self.cfg, self.connected, self.message, self.sent = cfg, False, "준비", []
    async def run(self, on_line):
        self.connected, self.message = True, "연결됨: stub " + self.cfg.ble_name
        on_line('{"type":"STATUS","state":"READY"}')
        await asyncio.Event().wait()
    async def send_line(self, line):
        if line == "FAIL":
            raise h.CarLinkError("BLE 전송 실패: stub")
        self.sent.append(line)
    async def close(self):
        await self.send_line('{"cmd":"STOP"}')
        print("STUB_SENT " + "|".join(self.sent), file=sys.stderr)

h.BleCarLink = StubLink
sys.exit(asyncio.run(h.main()))
''', encoding="utf-8")
    msgs = [{"t": "cfg", "mode": "ble", "ble_name": "PoliceCar-XIAO"},
            {"t": "send", "id": 1, "line": '{"cmd":"GET_STATUS"}'},
            {"t": "send", "id": 2, "line": "FAIL"}]
    p = subprocess.Popen([sys.executable, str(stub)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    import time
    for m in msgs:
        p.stdin.write(json.dumps(m) + "\n")
        p.stdin.flush()
        time.sleep(0.3)
    p.stdin.write(json.dumps({"t": "close"}) + "\n")
    p.stdin.flush()
    out, err = p.communicate(timeout=10)
    got = [json.loads(x) for x in out.splitlines() if x.strip()]
    assert {"t": "status", "connected": True, "message": "연결됨: stub PoliceCar-XIAO"} in got
    assert {"t": "line", "line": '{"type":"STATUS","state":"READY"}'} in got
    assert {"t": "sent", "id": 1, "ok": True} in got
    assert {"t": "sent", "id": 2, "ok": False, "error": "BLE 전송 실패: stub"} in got
    assert 'STUB_SENT {"cmd":"GET_STATUS"}|{"cmd":"STOP"}' in err   # 끝낼 때 차에 STOP
    assert p.returncode == 0
