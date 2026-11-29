"""실제 드론(TT) SDK 응답 확인 — 서버가 "Did not receive a response"로 드론에 못 붙을 때 원인을 가린다.

    Mac:      server/.venv/bin/python server/tools/tt_check.py
    Windows:  server\\.venv\\Scripts\\python.exe server\\tools\\tt_check.py

노트북 Wi-Fi를 드론(TELLO-…/RMTT-…)에 연결한 상태에서 실행한다.
주의: 드론은 켠 뒤 처음 말을 건 프로그램에만 대답한다(2026-11-29 실물). 이 도구를 돌린 뒤 서버를 쓰려면 드론을 껐다 켠다.
드론에 'command'(SDK 시작)와 'battery?'를 보내고 대답을 기다린다. 비행 명령은 보내지 않는다.
"""
from __future__ import annotations

import socket
import sys
import time

TT = ("192.168.10.1", 8889)


def ask(sock: socket.socket, cmd: str, wait_s: float = 3.0) -> str | None:
    sock.sendto(cmd.encode(), TT)
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        sock.settimeout(max(0.05, end - time.monotonic()))
        try:
            data, addr = sock.recvfrom(1024)
        except socket.timeout:
            break
        if addr[0] == TT[0]:
            return data.decode(errors="replace").strip()
    return None


def main() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("", 0))   # 아무 빈 포트 (서버가 쓰는 8889와 겹치지 않게)
    print(f"드론 {TT[0]}:{TT[1]}에 SDK 명령을 보냅니다 (내 포트 {s.getsockname()[1]})")
    try:
        r = ask(s, "command")
    except OSError as e:
        print(f"[실패] 보내지도 못했습니다: {e}")
        print("  → 'No route to host'면: 노트북 Wi-Fi가 드론에 연결됐는지 확인. Mac이면 터미널 앱에서 직접 실행했는지, "
              "가상환경이 uv Python인지 확인 (README 「실행하기 (Mac)」)")
        return 1
    if r is None:
        print("[응답 없음] 드론이 3초 안에 대답하지 않았습니다.")
        print("  → 1) 다른 프로그램(서버·폰 앱 등)이 먼저 드론에 말을 걸었으면 드론은 그쪽에만 대답함 → 드론을 껐다 켜고 10초 뒤 다시")
        print("  → 2) 폰의 RoboMaster/Tello 앱 등 다른 기기가 드론에 연결돼 있으면 끊기")
        return 1
    print(f"command → {r}")
    b = ask(s, "battery?")
    print(f"battery? → {b if b is not None else '(응답 없음)'}")
    print("[성공] 드론이 SDK 명령에 대답합니다. 서버를 쓰려면 드론을 껐다 켠 뒤 서버를 켜세요(드론은 처음 말을 건 프로그램에만 대답).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
