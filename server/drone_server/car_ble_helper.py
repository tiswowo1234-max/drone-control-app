"""차(UGV) 블루투스 전용 도우미 프로그램 — 서버가 따로 띄운다 (`[car] ble_process`, Mac 기본).

왜 따로 띄우나: macOS는 블루투스 권한이 없는 프로세스를 즉시 강제 종료(SIGABRT)한다. 서버 안에서 블루투스를 쓰면 그때 서버(드론 제어)까지 함께 꺼지므로,
블루투스만 별도 프로세스로 분리해 그 경우에도 서버는 살아 있게 한다. 도우미가 죽으면 서버가 다시 띄운다.
(처음엔 'bleak를 불러오면 드론 접속이 막힌다'고 보고 만들었으나 2026-11-29 실물 진단에서 틀린 것으로 확인 — docs/decisions.md)

서버와는 표준 입출력으로 한 줄에 JSON 하나씩 주고받는다 (네트워크 안 씀):
  서버 → 도우미:  {"t":"cfg", ...CarCfg 필드}  (맨 처음 한 번)
                 {"t":"send","id":n,"line":"..."}   {"t":"close"}
  도우미 → 서버:  {"t":"status","connected":bool,"message":"..."}   {"t":"line","line":"..."}  (차가 보낸 한 줄)
                 {"t":"sent","id":n,"ok":bool,"error":"..."}       {"t":"log","level":"INFO","msg":"..."}
블루투스 연결·재연결은 서버와 같은 BleCarLink 코드를 그대로 쓴다.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import sys
import threading

from .car import BleCarLink, CarLinkError
from .settings import CarCfg

_out_lock = threading.Lock()


def emit(obj: dict) -> None:
    data = json.dumps(obj, ensure_ascii=False)
    with _out_lock:
        sys.stdout.write(data + "\n")
        sys.stdout.flush()


class _ToServer(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            emit({"t": "log", "level": record.levelname, "name": record.name, "msg": record.getMessage()})
        except Exception:  # noqa: BLE001
            pass


def cfg_from_json(d: dict) -> CarCfg:
    names = {f.name for f in dataclasses.fields(CarCfg)}
    kw = {k: v for k, v in d.items() if k in names}
    if "mock_start_cm" in kw:
        kw["mock_start_cm"] = tuple(kw["mock_start_cm"])
    return CarCfg(**kw)


async def main() -> int:
    root = logging.getLogger()
    root.handlers[:] = [_ToServer()]
    root.setLevel(logging.INFO)
    logging.getLogger("bleak").setLevel(logging.WARNING)

    loop = asyncio.get_running_loop()
    inbox: asyncio.Queue = asyncio.Queue()

    def read_stdin() -> None:   # 표준 입력은 스레드에서 읽어 이벤트 루프로 넘긴다
        for raw in sys.stdin:
            loop.call_soon_threadsafe(inbox.put_nowait, raw)
        loop.call_soon_threadsafe(inbox.put_nowait, None)   # 서버가 닫음
    threading.Thread(target=read_stdin, daemon=True).start()

    first = await inbox.get()
    if first is None:
        return 0
    msg = json.loads(first)
    link = BleCarLink(cfg_from_json({k: v for k, v in msg.items() if k != "t"}))

    last = [None]

    async def report_status() -> None:
        while True:
            st = (link.connected, link.message)
            if st != last[0]:
                last[0] = st
                emit({"t": "status", "connected": st[0], "message": st[1]})
            await asyncio.sleep(0.1)

    async def send(mid, line: str) -> None:
        try:
            await link.send_line(line)
            emit({"t": "sent", "id": mid, "ok": True})
        except CarLinkError as e:
            emit({"t": "sent", "id": mid, "ok": False, "error": str(e)})

    tasks = [asyncio.create_task(link.run(lambda line: emit({"t": "line", "line": line}))),
             asyncio.create_task(report_status())]
    pending: set[asyncio.Task] = set()
    try:
        while True:
            raw = await inbox.get()
            if raw is None:
                break
            try:
                m = json.loads(raw)
            except ValueError:
                continue
            if m.get("t") == "send":
                t = asyncio.create_task(send(m.get("id"), str(m.get("line", ""))))
                pending.add(t)
                t.add_done_callback(pending.discard)
            elif m.get("t") == "close":
                break
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(link.close(), 3.0)   # 끝낼 때 STOP을 보내고 연결을 끊는다
        for t in tasks:
            t.cancel()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
