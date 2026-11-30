"""실제 드론 명령이 두 번 실행되지 않게 (2026-11-29 실물): djitellopy 재시도 끄기 + 대답 기다리는 시간 늘리기."""
import sys
import types
from dataclasses import replace

import pytest

from drone_server.backends import real as realmod
from drone_server.settings import TelloCfg, load_settings


class FakeTello:
    """djitellopy.Tello의 재시도 동작만 흉내: 대답이 안 오면 retry_count번까지 같은 명령을 다시 보낸다."""
    slow = set()   # 이 명령은 대답이 timeout보다 늦게 온다 (TT가 실행 중)

    def __init__(self, retry_count=3, **_kw):
        self.retry_count = retry_count
        self.sent = []

    def send_command_with_return(self, command, timeout=7):
        if type(timeout) is not int:   # 진짜 djitellopy(@enforce_types)도 int가 아니면 거부한다 (2026-11-29 실물에서 걸림)
            raise TypeError(f"Unexpected type for 'timeout' (expected <class 'int'> but found {type(timeout)})")
        self.sent.append((command, timeout))
        took = 12 if command in self.slow else 1   # 하강이 섞인 go·큰 회전은 약 12초
        return "ok" if took <= timeout else f"Aborting command '{command}'. Did not receive a response after {timeout} seconds"

    def send_control_command(self, command, timeout=7):
        if type(timeout) is not int:
            raise TypeError(f"Unexpected type for 'timeout' (expected <class 'int'> but found {type(timeout)})")
        for _ in range(self.retry_count):
            if "ok" in self.send_command_with_return(command, timeout=timeout):
                return True
        raise RuntimeError(f"Command '{command}' was unsuccessful")

    def connect(self, *a, **kw):
        self.send_control_command("command")


@pytest.fixture
def fake_djitellopy(monkeypatch):
    mod = types.ModuleType("djitellopy")
    mod.Tello = FakeTello
    monkeypatch.setitem(sys.modules, "djitellopy", mod)
    FakeTello.slow = {"cw 163", "go 26 9 -29 15"}
    yield


def make_tello(settings, **cfg):
    s = replace(settings, real=replace(settings.real, **cfg))
    return realmod.create_real_backend(s)._make_cmd()


def test_slow_moves_are_sent_once_with_long_timeout(settings, fake_djitellopy):
    t = make_tello(settings, cmd_timeout_s=20.0, cmd_retries=1)
    assert t.retry_count == 1
    assert t.send_control_command("cw 163") is True
    assert t.send_control_command("go 26 9 -29 15") is True
    assert t.sent == [("cw 163", 20), ("go 26 9 -29 15", 20)]   # 한 번씩만, 20초 기다림


def test_old_defaults_would_send_twice(settings, fake_djitellopy):
    # 고치기 전(djitellopy 기본 7초·3번): 같은 회전이 여러 번 나간다 → 실물에서 326° 돎
    t = make_tello(settings, cmd_timeout_s=7.0, cmd_retries=3)
    with pytest.raises(RuntimeError):
        t.send_control_command("cw 163")
    assert [c for c, _ in t.sent] == ["cw 163"] * 3


def test_longer_explicit_timeout_is_kept(settings, fake_djitellopy):
    t = make_tello(settings, cmd_timeout_s=20.0, cmd_retries=1)
    t.send_control_command("takeoff", timeout=30)    # djitellopy가 이륙에 더 긴 시간을 주면 그대로
    assert t.sent[-1] == ("takeoff", 30)


def test_settings_file_disables_retries():
    s = load_settings()
    assert s.real.cmd_retries == 1
    # 대기는 실측 최대 대답(약 10.4초)보다 길고, TT 15초 자동 착륙보다 짧아야 한다. 늦으면 그 전에 유지 신호
    assert 10.5 <= s.real.cmd_timeout_s < 15 and 0 < s.real.stuck_keepalive_s < s.real.cmd_timeout_s
    assert TelloCfg().cmd_retries == 3   # 코드 기본값은 djitellopy와 같음 (sim은 그대로)


def test_real_djitellopy_accepts_wrapped_timeout(settings, monkeypatch):
    """진짜 djitellopy의 형식 검사를 통과하는지 (네트워크 없이: 보내는 부분만 바꿈)."""
    from djitellopy import Tello
    monkeypatch.setattr(Tello, "__init__", lambda self, *a, **kw: setattr(self, "retry_count", kw.get("retry_count", 3)))
    seen = []
    monkeypatch.setattr(Tello, "send_command_with_return",
                        lambda self, command, timeout=7: seen.append((command, timeout)) or "ok")
    t = make_tello(settings, cmd_timeout_s=20.0, cmd_retries=1)
    assert t.send_control_command("cw 163") is True
    assert seen == [("cw 163", 20)]
