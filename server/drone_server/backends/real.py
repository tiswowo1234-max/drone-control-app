"""real 백엔드 — 실제 RoboMaster TT (진짜 djitellopy, `pip install djitellopy`).

아직 실기체로 검증하지 않은 '자리'다. 구조는 sim과 같고(TelloBackend), 차이는:
- 상태는 TT가 UDP 8890으로 계속 보내 주므로 같은 Tello 객체로 읽는다 (연결 1개).
- 진행 중 이동은 SDK 3.0 'stop' 명령으로 즉시 멈출 수 있다 (interrupt).
- 위치는 PositionProvider로 갈아 끼운다: estimate(기본) 또는 mission_pad(조원 구현).
"""
from __future__ import annotations

import math
from typing import Any

from ..models import Pose
from ..positioning import DeadReckoningProvider, MissionPadProvider, PositionProvider, VisionProvider
from ..settings import Settings
from .tello import TelloBackend


def make_position_provider(settings: Settings) -> PositionProvider:
    home = Pose(settings.home_x_cm, settings.home_y_cm, 0.0, 0.0)
    dr = DeadReckoningProvider(home)
    src = settings.real.pos_source
    if src == "estimate":
        return dr
    if src == "vision":
        return VisionProvider(dr, settings.vision.stale_s, jump=settings.vision)
    if src == "mission_pad":
        pads = {
            int(p["mid"]): {"x_cm": float(p["x_cm"]), "y_cm": float(p["y_cm"]), "rot_deg": float(p.get("rot_deg", 0))}
            for p in settings.raw.get("mission_pads", [])
        }
        if not pads:
            raise ValueError("pos_source = mission_pad 인데 settings.toml에 [[mission_pads]]가 없습니다")
        return MissionPadProvider(pads, dr)
    raise ValueError(f"[real] pos_source는 estimate | mission_pad | vision: {src!r}")


def set_camera_mode(t: Any, mode: str) -> None:
    """위치 추적 카메라 모드를 TT에 반영한다 (docs/api.md 11장).

    tt_down: downvision 1 → streamon (TT가 하단 카메라 영상을 UDP 11111로 노트북에 보낸다).
             하단 카메라로 먼저 바꾼 뒤 영상을 켠다 — 실물에서 동작이 확인된 사용자 코드의 순서(2026-11-21).
    esp32:   streamoff (TT 영상은 쓰지 않는다)
    영상(UDP 11111)은 vision/ 연결 프로그램이 받는다. 서버는 명령만 보내고 영상 포트를 열지 않는다
    (그래서 djitellopy의 streamon()/get_frame_read() 대신 명령 문자열을 직접 보낸다).
    """
    if mode == "tt_down":
        t.send_control_command("downvision 1")
        t.send_control_command("streamon")
    else:
        t.send_control_command("streamoff")


def limit_command_retries(t: Any, timeout_s: float) -> None:
    """djitellopy 명령의 대답 대기 시간을 timeout_s 이상으로 늘린다 (시도 횟수는 Tello(retry_count=)로).

    djitellopy는 대답이 7초 안에 없으면 같은 명령을 다시 보낸다(기본 3번). TT는 첫 명령을 이미 실행 중이라
    이동·회전이 두 번 실행된다 — 2026-11-29 실물: 'go 26 9 -29'(하강 포함)·'cw 163'이 7초를 넘겨 다시 보내져
    태그를 지나치고 326° 돌았다. 그래서 다시 보내지 않고(cmd_retries = 1) 대신 충분히 기다린다.
    send_control_command의 timeout 기본값은 함수를 만들 때 7초로 박혀 있어, 이 객체의 메서드를 감싸서 바꾼다."""
    orig = t.send_control_command
    limit = int(math.ceil(timeout_s))   # djitellopy는 timeout이 int가 아니면 거부한다 (enforce_types)

    def send_control_command(command: str, timeout: int = limit) -> bool:
        return orig(command, timeout=max(int(math.ceil(timeout)), limit))
    t.send_control_command = send_control_command


def create_real_backend(settings: Settings) -> TelloBackend:
    try:
        from djitellopy import Tello  # noqa: PLC0415 — 실제 라이브러리
    except ImportError as e:
        raise RuntimeError("실제 드론용 djitellopy가 없습니다: .venv\\Scripts\\python.exe -m pip install djitellopy") from e

    cfg = settings.real
    provider = make_position_provider(settings)
    use_pads = cfg.pos_source == "mission_pad"

    def make() -> Any:
        t = Tello(retry_count=cfg.cmd_retries)
        limit_command_retries(t, cfg.cmd_timeout_s)
        orig_connect = t.connect

        def connect(*a, **kw):
            orig_connect(*a, **kw)
            if use_pads:
                t.enable_mission_pads()
                t.set_mission_pad_detection_direction(0)  # 0 = 아래쪽만
        t.connect = connect
        return t

    def stop_now(t: Any) -> None:
        t.send_command_without_return("stop")  # SDK 3.0: 언제든 제자리 호버링

    return TelloBackend(
        name="real", cfg=cfg, provider=provider,
        home=Pose(settings.home_x_cm, settings.home_y_cm, 0.0, 0.0),
        make_cmd_tello=make, make_monitor_tello=None,
        read_state=lambda t: t.get_current_state(),
        interrupt=stop_now,
        camera_mode=set_camera_mode,
    )
