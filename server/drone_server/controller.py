"""명령 처리·안전 검사·비행 상태(mode) 관리.

- 명령(cmd)을 받으면 검사 후 바로 ack를 돌려주고, 실제 비행은 '미션' 작업(asyncio Task)으로 실행한다.
- 새 명령이 오면 진행 중 미션을 취소한다. stop/land/emergency는 언제든 우선 처리된다.
- 감시 루프: 앱 ping 끊김 → 자동 착륙, 배터리 경고, 드론 연결 변화 알림.
- (v0.9) 사진 확인: 출동 중 vision이 검은 테두리 사진을 보면 출동을 멈추고 미션 _m_inspect로 정렬·촬영한다 (api.md 14장).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable

from .backends.base import DroneBackend
from .safety import SafetyError, check_battery, check_target, clamp_alt
from .settings import INCIDENT_MODES, VISION_MODES, FollowCfg, Settings
from .tags import load_tags, nearest_tag, tag_photo_geometry

log = logging.getLogger("drone_server.controller")

COMMANDS = ("takeoff", "goto", "stop", "land", "return_home", "emergency", "set_vision_mode", "follow_start",
            "set_incident_mode", "photo_check", "demo_start")
# mode 3 경보 태그를 보면 멈출 비행 상태 (api.md 15.3). 이륙·정렬·착륙·비상정지·사진 확인 중에는 알리기만 한다
TAG_STOP_MODES = ("moving", "returning", "following")
FLIGHT_MODES = ("taking_off", "hovering", "moving", "returning", "landing", "following", "inspecting")

EventSink = Callable[[dict], Awaitable[None]]


def make_ack(cmd_id: Any, error: str | None = None, message: str | None = None) -> dict:
    ack: dict[str, Any] = {"type": "ack", "id": cmd_id, "ok": error is None}
    if error is not None:
        ack["error"] = error
        ack["message"] = message or error
    return ack


def make_event(level: str, code: str, message: str) -> dict:
    return {"type": "event", "level": level, "code": code, "message": message}


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def follow_velocity(fwd_cm: float, right_cm: float, rel_yaw_deg: float, f: FollowCfg) -> tuple[float, float]:
    """UGV 따라가기 속도 (드론 기준 앞·오른쪽 cm/s).

    fwd_cm, right_cm = 드론 하단 카메라가 본 차 태그의 드론 기준 위치, rel_yaw_deg = 차 앞쪽 - 드론 앞쪽 (시계 +).
    목표 = 차 뒤 distance_cm 지점. 거기까지의 거리에 비례한 속도(gain_per_s), 상한 max_speed_cm_s,
    deadband_cm 안이면 0 (작은 흔들림에 드론이 떨지 않게)."""
    th = math.radians(rel_yaw_deg)
    ef = fwd_cm - f.distance_cm * math.cos(th)     # 차 앞쪽 = 드론 기준 (cos θ, sin θ)
    er = right_cm - f.distance_cm * math.sin(th)
    if math.hypot(ef, er) < f.deadband_cm:
        return 0.0, 0.0
    vf, vr = ef * f.gain_per_s, er * f.gain_per_s
    n = math.hypot(vf, vr)
    if n > f.max_speed_cm_s:
        vf, vr = vf * f.max_speed_cm_s / n, vr * f.max_speed_cm_s / n
    return vf, vr


def inspect_alt_cm(s: Settings, vision_mode: str) -> float:
    """사진 확인 촬영 높이 (카메라 ~ 사진, cm, api.md 14.3).

    바깥 테두리(17x23cm)가 화면의 fill_frac을 채우는 높이. 정렬 뒤 사진 긴 변 = 드론 앞뒤 축이므로,
    카메라 장착 yaw가 ±90°에 가까우면(TT 하단 -90°) 긴 변이 화면 가로, 아니면 세로에 놓인다.
    TT 바닥 센서가 낮은 높이에서 불안정해 [inspect]·[limits] min_alt_cm보다 낮게는 내려가지 않는다."""
    i = s.inspect
    w_px, h_px, hfov, mount = s.bridge.camera(vision_mode)
    th = math.tan(math.radians(hfov) / 2.0)
    tv = th * h_px / w_px
    short, long = i.outer_cm
    along_width = abs(math.sin(math.radians(mount))) >= math.sqrt(0.5)
    on_w, on_h = (long, short) if along_width else (short, long)
    need = max(on_w / (2.0 * th * i.fill_frac), on_h / (2.0 * tv * i.fill_frac))
    return max(need, i.min_alt_cm, s.limits.min_alt_cm)


def _clamp_vec(a: float, b: float, limit: float) -> tuple[float, float]:
    n = math.hypot(a, b)
    if n > limit > 0:
        return a * limit / n, b * limit / n
    return a, b


@dataclass(frozen=True)
class PhotoRel:
    """vision이 본 검은 테두리 사진 (드론 기준, api.md 14.2)."""
    fwd_cm: float
    right_cm: float
    height_cm: float
    rel_yaw_deg: float           # 드론 앞쪽 → 사진 긴 변, 시계 +, (-90, 90]
    full_view: bool = True
    map_xy: tuple[float, float] | None = None


class Controller:
    def __init__(self, settings: Settings, backend: DroneBackend, emit: EventSink | None = None,
                 vision_link: Any = None):
        self.s = settings
        self.b = backend
        self._emit = emit
        self.vision_link = vision_link  # VisionLink (위치 추적 모드, docs/api.md 11장). None이면 state.vision 없음
        self.mode = "idle"
        self.target: tuple[float, float] | None = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.last_alive = time.monotonic()
        self._low_batt_warned = False
        self._was_connected: bool | None = None
        # 초기 정렬 (2026-11-25): 연결 후 첫 이륙 때 가장 가까운 태그 위에서 위치·방향을 확정한다
        self.aligned = False
        self._tags = load_tags(settings) if settings.align.enabled else []
        # UGV 따라가기: vision이 보낸 '드론 기준 차 위치' 최신 값 (POST /vision/ugv_rel)
        self.ugv_rel: tuple[float, float, float] | None = None   # (앞 cm, 오른쪽 cm, 차 방향 - 드론 방향 °)
        self.ugv_rel_at: float | None = None
        # 사진 확인 (v0.9): vision이 보낸 '드론 기준 사진 위치' 최신 값 (POST /vision/photo_rel)
        self.photo_rel: PhotoRel | None = None
        self.photo_rel_at: float | None = None
        self.photo_map: tuple[float, float] | None = None   # 마지막으로 '측정된' 사진 지도 위치 (cm)
        self.photo_map_at: float | None = None
        self._inspected: list[tuple[float, float, float]] = []   # 최근 확인한 사진 (x cm, y cm, 시각)
        self._incident_mode = settings.incident.method            # vision_link가 없을 때(시험) 쓰는 값
        self.alerted_tags: dict[int, str] = {}                     # mode 3: 이미 알린 태그 → 처음 사건 id
        self.tag_photo_geo = tag_photo_geometry(settings)          # mode 4: 태그 옆 고정 사진 위치 (없으면 None)
        self.car = None                                            # CarController (app.py가 넣음, 시연 시퀀스용)
        self._goto_target: tuple[float, float] | None = None
        self.inspect_armed = False           # goto로 켜지고, 사진 확인 시작·다른 명령으로 꺼진다 (출동당 한 번)
        self._photo_obs: deque[float] = deque()
        self._cap_seq = 0
        self._capture_waiters: dict[str, asyncio.Future] = {}

    # ------------------------------------------------------------------ 출력
    async def event(self, level: str, code: str, message: str) -> None:
        log.info("event %s %s %s", level, code, message)
        if self._emit:
            await self._emit(make_event(level, code, message))

    def state_message(self) -> dict:
        t = self.b.telemetry()
        pos = t.pos.to_json() if t.pos else None
        if pos is not None and t.vision_z_cm is not None:
            pos["z_cm"] = round(t.vision_z_cm, 1)  # 카메라 추정 높이는 표시에만 (7.2 z_m)
        msg = {
            "type": "state",
            "ts": round(time.time(), 3),
            "connected": t.connected,
            "flying": t.flying,
            "mode": self.mode,
            "pos": pos,
            "pos_source": t.pos_source,
            "target": {"x_cm": round(self.target[0], 1), "y_cm": round(self.target[1], 1)} if self.target else None,
            "battery_pct": None if t.battery_pct is None else int(round(t.battery_pct)),
        }
        if self.vision_link is not None:
            msg["vision"] = self.vision_link.state()
        msg["incident_mode"] = self.incident_mode
        return msg

    def _default_z(self, t) -> float:
        """z_cm을 생략한 goto·귀환의 고도 (docs/api.md 4.1).
        fixed_alt = true → 항상 default_alt_cm (v0.7, 시연 전 고도 고정)
        false → 비행 중이면 현재 고도를 min~max로 맞춘 값, 착지 상태면 default_alt_cm"""
        if self.s.limits.fixed_alt or not (t.flying and t.pos):
            return self.s.limits.default_alt_cm
        return clamp_alt(self.s, t.pos.z_cm)

    def on_ugv_relative(self, fwd_cm: float, right_cm: float, rel_yaw_deg: float) -> None:
        """드론 하단 카메라가 차 태그를 봄 (드론 기준 상대 위치)."""
        self.ugv_rel, self.ugv_rel_at = (fwd_cm, right_cm, rel_yaw_deg), time.monotonic()

    def ugv_rel_age(self) -> float | None:
        return None if self.ugv_rel_at is None else time.monotonic() - self.ugv_rel_at

    # ------------------------------------------------------------------ 사진 확인 (v0.9)
    @property
    def incident_mode(self) -> str:
        """지금 사건 경보 모드 (v0.10): border / slot / tag (앱 설정에서 바꿈)."""
        vl = self.vision_link
        m = getattr(vl, "incident_mode", None) if vl is not None else None
        return m if isinstance(m, str) else self._incident_mode

    def _inspect_on(self) -> bool:
        return self.s.inspect.enabled and self.incident_mode == "border"

    async def on_tag_alert(self, tag_id: int) -> bool:
        """mode 3 경보 태그를 처음 봄 → 출동·귀환·따라가기 중이면 멈추고 호버링 (api.md 15.3). 멈췄으면 True."""
        async with self._lock:
            t = self.b.telemetry()
            if not (t.connected and t.flying and self.mode in TAG_STOP_MODES):
                return False
            log.info("경보 태그 %d번: %s 중 멈추고 호버링", tag_id, self.mode)
            await self._cancel_mission()
            self._disarm()
            self.mode, self.target = "hovering", None
            self._start(self._m_hover())
            return True

    def _disarm(self) -> None:
        self.inspect_armed = False
        self._photo_obs.clear()

    def _photo_map_estimate(self, rel: PhotoRel) -> tuple[float, float] | None:
        """사진 지도 위치: vision이 잰 값, 없으면 서버가 아는 드론 위치·방향 + 드론 기준 위치."""
        if rel.map_xy is not None:
            return rel.map_xy
        p = self.b.telemetry().pos
        if p is None:
            return None
        r = math.radians(p.yaw_deg)
        return (p.x_cm + rel.fwd_cm * math.sin(r) + rel.right_cm * math.cos(r),
                p.y_cm + rel.fwd_cm * math.cos(r) - rel.right_cm * math.sin(r))

    def _recently_inspected(self, xy: tuple[float, float] | None) -> bool:
        """방금 확인한 사진인가 (revisit_cm 안, revisit_s 안). 출동 목표가 그 사진이면 사용자가 다시 보려는 것 → False."""
        i = self.s.inspect
        now = time.monotonic()
        self._inspected = [e for e in self._inspected if now - e[2] <= i.revisit_s]
        if xy is None:
            return False
        for x, y, _ in self._inspected:
            if math.hypot(xy[0] - x, xy[1] - y) <= i.revisit_cm:
                tg = self._goto_target
                return not (tg is not None and math.hypot(tg[0] - x, tg[1] - y) <= i.revisit_cm)
        return False

    async def on_photo_relative(self, rel: PhotoRel) -> bool:
        """vision이 검은 테두리 사진을 봄. 감지가 켜져 있고 출동 중(이동·도착 호버링)이며
        trigger_window_s 안에 trigger_min_obs번 보였으면 출동을 멈추고 사진 확인을 시작한다. 시작했으면 True."""
        now = time.monotonic()
        self.photo_rel, self.photo_rel_at = rel, now
        if rel.map_xy is not None:
            self.photo_map, self.photo_map_at = rel.map_xy, now
        i = self.s.inspect
        if not (self._inspect_on() and self.inspect_armed and self.mode in ("moving", "hovering")):
            return False
        xy = self._photo_map_estimate(rel)
        if self._recently_inspected(xy):
            return False
        obs = self._photo_obs
        obs.append(now)
        while obs and obs[0] < now - i.trigger_window_s:
            obs.popleft()
        if len(obs) < i.trigger_min_obs:
            return False
        async with self._lock:
            t = self.b.telemetry()
            if not (self.inspect_armed and self.mode in ("moving", "hovering") and t.connected and t.flying):
                return False
            self._disarm()
            await self._cancel_mission()
            log.info("사진 발견: 드론 기준 앞 %.1f 오른쪽 %.1f cm, 높이 %.1f cm, 긴 변 %.1f°%s",
                     rel.fwd_cm, rel.right_cm, rel.height_cm, rel.rel_yaw_deg,
                     f", 지도 ({rel.map_xy[0]:.1f}, {rel.map_xy[1]:.1f}) cm" if rel.map_xy else "")
            if xy is not None:
                self._inspected.append((xy[0], xy[1], time.monotonic()))
            self.mode, self.target = "inspecting", rel.map_xy
            self._start(self._m_inspect())
        return True

    def recent_photo_map(self, max_age_s: float) -> tuple[float, float] | None:
        """max_age_s 안에 측정된 사진 지도 위치 (cm). 촬영 높이(30cm)에서는 바닥 태그가 안 보여
        촬영 장에 위치가 없을 수 있다 → 정렬 중 마지막으로 잰 값으로 사건 위치를 채운다 (api.md 14.3)."""
        if self.photo_map is None or self.photo_map_at is None or time.monotonic() - self.photo_map_at > max_age_s:
            return None
        return self.photo_map

    def on_incident(self, capture_id: str | None) -> None:
        """사건 보고가 들어옴 → 그 촬영 요청을 기다리던 미션을 깨운다."""
        fut = self._capture_waiters.get(capture_id) if capture_id else None
        if fut is not None and not fut.done():
            fut.set_result(True)

    def note_alive(self) -> None:
        """제어 앱의 ping(또는 명령)을 받았을 때 호출."""
        self.last_alive = time.monotonic()

    # ------------------------------------------------------------------ 미션
    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _cancel_mission(self) -> None:
        task, self._task = self._task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 — 취소/실패 모두 여기서 정리
                pass

    def _start(self, coro: Awaitable[None]) -> None:
        self._task = asyncio.create_task(self._run(coro))

    async def _run(self, coro: Awaitable[None]) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("mission failed")
            flying = self.b.telemetry().flying
            self.mode = "hovering" if flying else "idle"
            self.target = None
            await self.event("error", "CMD_FAILED", f"명령 실행 실패: {e}")

    async def _m_takeoff(self) -> None:
        self.mode = "taking_off"
        await self.b.takeoff()
        await self._align(self.s.limits.default_alt_cm)
        p = self.b.telemetry().pos
        if p is not None:
            await self.b.move_to(p.x_cm, p.y_cm, self.s.limits.default_alt_cm)
        self.mode = "hovering"

    async def _m_goto(self, x: float, y: float, z: float) -> None:
        self.target = (x, y)
        if not self.b.telemetry().flying:
            self.mode = "taking_off"
            await self.b.takeoff()
            await self._align(z)
        self.mode = "moving"
        sent = await self.b.move_to(x, y, z)
        self.mode = "hovering"
        self.target = None
        if sent == 0:
            await self.event("info", "TARGET_TOO_CLOSE",
                             "목표가 현재 위치에서 20cm 이내라 이동하지 않았습니다 (드론 최소 이동 거리)")

    async def _m_land(self) -> None:
        self.mode = "landing"
        self.target = None
        await self.b.land()
        self.mode = "idle"

    async def _m_return_home(self, z: float) -> None:
        self.mode = "returning"
        self.target = (self.s.home_x_cm, self.s.home_y_cm)
        await self.b.move_to(self.s.home_x_cm, self.s.home_y_cm, z)
        await self._m_land()

    async def _align(self, z: float) -> None:
        """초기 정렬: 이륙 직후 가장 가까운 AprilTag 위로 가서, 카메라 위치(와 real이면 방향 보정값)가
        충분히 모일 때까지 호버링한다. 성공하면 다시 연결될 때까지 하지 않는다. 실패해도 비행은 계속한다.

        왜: 서버는 '드론을 home에 지도 위쪽을 보게 놓고 켰다'고 가정하고 시작한다. 놓은 위치·방향이 조금만 틀려도
        첫 이동이 어긋나므로(2026-11-25 실물: 지나침), 출동 전에 태그 바로 위(왜곡이 가장 작은 화면 가운데)에서
        위치와 방향을 확정한다. mode는 'taking_off'로 둔다(앱에는 '이륙 중', 그동안 goto는 BUSY)."""
        c = self.s.align
        v = self.b.vision
        if self.aligned or not c.enabled or v is None or not self._tags:
            return
        t_end = time.monotonic() + c.wait_fix_s
        while not v.fresh() and time.monotonic() < t_end:   # 이륙 직후 첫 카메라 위치를 잠깐 기다린다
            await asyncio.sleep(0.1)
        p = self.b.telemetry().pos
        if p is None:
            await self.event("warn", "ALIGN_SKIPPED", "현재 위치를 몰라 초기 정렬을 건너뜁니다")
            return
        tag, dist = nearest_tag(self._tags, p.x_cm, p.y_cm)
        if dist > c.max_tag_dist_cm:
            await self.event("warn", "ALIGN_SKIPPED",
                             f"가장 가까운 태그(ID {tag.id})가 {dist:.0f}cm 떨어져 있어 초기 정렬을 건너뜁니다")
            return
        await self.event("info", "ALIGN_START", f"초기 정렬: 태그 ID {tag.id} 위로 가서 위치·방향을 맞춥니다")
        log.info("초기 정렬: 현재 (%.1f, %.1f) cm [%s] → 태그 ID %d (%.1f, %.1f) cm, 거리 %.1f cm",
                 p.x_cm, p.y_cm, self.b.telemetry().pos_source, tag.id, tag.x_cm, tag.y_cm, dist)
        prev_target, self.target = self.target, (tag.x_cm, tag.y_cm)
        try:
            await self.b.move_to(tag.x_cm, tag.y_cm, z)
            seq0 = v.seq
            t_end = time.monotonic() + c.timeout_s
            n, heading = 0, None
            while time.monotonic() < t_end:
                n = v.fixes_since(seq0, c.min_confidence)
                heading = self.b.heading_ready()
                if n >= c.min_fixes and (not c.require_heading or heading is not False):
                    self.aligned = True
                    p = self.b.telemetry().pos
                    off = getattr(self.b, "heading_offset_deg", None)
                    note = "" if off is None else f", 방향 보정 {off:+.0f}°"
                    where = "" if p is None else f" 위치 ({p.x_cm:.0f}, {p.y_cm:.0f}) cm"
                    await self.event("info", "ALIGN_DONE", f"초기 정렬 완료: 태그 ID {tag.id}{where}{note}")
                    return
                await asyncio.sleep(0.1)
            why = f"카메라 위치 {n}/{c.min_fixes}개" + (", 방향 미확정" if heading is False else "")
            await self.event("warn", "ALIGN_FAILED",
                             f"초기 정렬 실패: 태그 ID {tag.id} 위에서 {c.timeout_s:g}초 동안 {why} — 추정 위치로 계속합니다")
        finally:
            self.target = prev_target

    def _edge_guard(self, vf: float, vr: float) -> tuple[float, float, bool]:
        """지금 속도로 edge_lookahead_s 뒤 위치가 지도 경계·반경·금지 구역 밖이면 속도 0. (속도, 막았는지)
        이미 밖에 있으면 이륙 지점 쪽으로 가까워지는 움직임만 허용한다."""
        if vf == 0.0 and vr == 0.0:
            return vf, vr, False
        p = self.b.telemetry().pos
        if p is None:
            return vf, vr, False
        la = self.s.follow.edge_lookahead_s
        r = math.radians(p.yaw_deg)
        nx = p.x_cm + (vf * math.sin(r) + vr * math.cos(r)) * la
        ny = p.y_cm + (vf * math.cos(r) - vr * math.sin(r)) * la
        z = self.s.limits.default_alt_cm
        try:
            check_target(self.s, nx, ny, z, (p.x_cm, p.y_cm))
            return vf, vr, False
        except SafetyError:
            pass
        try:
            check_target(self.s, p.x_cm, p.y_cm, z)
        except SafetyError:   # 이미 밖: 안쪽(이륙 지점 쪽)으로 가는 것만
            hx, hy = self.s.home_x_cm, self.s.home_y_cm
            if math.hypot(nx - hx, ny - hy) < math.hypot(p.x_cm - hx, p.y_cm - hy):
                return vf, vr, False
        return 0.0, 0.0, True

    async def _m_follow(self, stop_when=None) -> None:
        """UGV 따라가기 (rc 속도 명령). stop·land·emergency·앱 끊김 착륙은 이 미션을 취소해 우선 처리된다.

        차가 보이면(lost_s 안) 차 뒤 distance_cm 지점으로 간다. 잠깐 놓치면(coast_s까지) **마지막으로 본 차 위치 쪽으로**
        천천히 간다 — 차는 보통 화면 가장자리로 빠져나가며 사라지므로 그쪽으로 가면 다시 보인다.
        놓친 뒤 드론이 움직인 거리는 보낸 속도로 계산해 뺀다 (기수는 고정이라 드론 기준 좌표가 그대로 유지된다)."""
        f = self.s.follow
        self.mode, self.target = "following", None
        edge_warned = False
        seen_at = None                 # 마지막으로 쓴 관측 시각
        moved = [0.0, 0.0]             # 그 관측 뒤 드론이 움직인 거리 (드론 기준 앞·오른쪽 cm)
        vf = vr = 0.0
        t_prev = time.monotonic()
        await self.event("info", "FOLLOW_START", f"차 따라가기를 시작합니다 (차 뒤 {f.distance_cm:g}cm)")
        try:
            while True:
                now = time.monotonic()
                moved[0] += vf * (now - t_prev)
                moved[1] += vr * (now - t_prev)
                t_prev = now
                if stop_when is not None and stop_when():
                    break                      # 시연: 차 경로가 끝나 멈출 때 (api.md 17장)
                age = self.ugv_rel_age()
                if self.ugv_rel_at != seen_at:
                    seen_at, moved = self.ugv_rel_at, [0.0, 0.0]
                if age is not None and age <= f.lost_s and self.ugv_rel is not None:
                    fwd, right, rel = self.ugv_rel
                    vf, vr = follow_velocity(fwd - moved[0], right - moved[1], rel, f)
                elif age is not None and age <= f.coast_s and self.ugv_rel is not None:
                    # 잠깐 놓침: 마지막으로 본 차 위치(차 뒤가 아니라 차 자체) 쪽으로 천천히
                    seek = replace(f, distance_cm=0.0, max_speed_cm_s=f.max_speed_cm_s * f.coast_scale)
                    vf, vr = follow_velocity(self.ugv_rel[0] - moved[0], self.ugv_rel[1] - moved[1], 0.0, seek)
                else:
                    log.info("따라가기: 차를 %.1f초 동안 못 봐서 멈춥니다", age if age is not None else -1)
                    await self.event("warn", "UGV_LOST",
                                     f"차를 {f.coast_s:g}초 동안 못 봐서 따라가기를 멈추고 제자리에 떠 있습니다")
                    vf = vr = 0.0
                    break
                vf, vr, blocked = self._edge_guard(vf, vr)
                if blocked and not edge_warned:
                    await self.event("warn", "FOLLOW_EDGE", "지도 경계·비행 반경에 닿아 그 방향으로는 따라가지 않습니다")
                edge_warned = blocked
                await self.b.set_velocity(vf, vr, 0.0, 0.0)
                await asyncio.sleep(f.period_s)
        finally:
            with contextlib.suppress(Exception):   # 취소(stop·착륙)·실패 때도 반드시 멈춘다
                await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)
        self.mode = "hovering"

    async def _m_inspect(self) -> None:
        """사진 확인 (api.md 14.3): 멈춤 → 중심 맞춤·회전·하강 → 촬영 요청 → 비행 고도로 올라가 호버링.
        미션이므로 stop·land·emergency·goto·앱 끊김 착륙이 취소하고 먼저 처리된다(취소돼도 속도 0을 보낸다)."""
        i = self.s.inspect
        t0 = time.monotonic()
        if not i.align_before_capture:
            await self._capture_at_flight_alt("PHOTO_FOUND", "사진을 찾았습니다. 멈추고 이 높이에서 사진을 찍어 보냅니다",
                                              self._border_observe, None)
            return
        vmode = self.vision_link.mode if self.vision_link is not None else self.s.bridge.default_mode
        alt_goal = inspect_alt_cm(self.s, vmode)
        await self.event("info", "PHOTO_FOUND", f"사진을 찾았습니다. 멈추고 사진 위에 맞춘 뒤 {alt_goal:.0f}cm 높이에서 촬영합니다")
        captured = False
        try:
            await self.b.hover()
            result = await self._inspect_align(alt_goal, t0)
            await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)
            if result == "ok":
                captured = await self._inspect_capture()
            elif result == "lost":
                await self.event("warn", "PHOTO_LOST",
                                 f"사진을 {i.coast_s:g}초 동안 못 봐서 사진 확인을 그만두고 비행 고도로 올라갑니다")
            else:
                await self.event("warn", "INSPECT_TIMEOUT",
                                 f"{i.align_timeout_s:g}초 안에 사진 위에 맞추지 못해 그만두고 비행 고도로 올라갑니다")
            await self._climb_to(self.s.limits.default_alt_cm)
        finally:
            with contextlib.suppress(Exception):   # 취소(stop·착륙)·실패 때도 반드시 멈춘다
                await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)
        self.mode, self.target = "hovering", None
        if captured:
            await self.event("info", "INSPECT_DONE", "사진을 찍어 보냈습니다. 비행 고도에서 제자리에 떠 있습니다")

    async def _capture_at_flight_alt(self, code: str | None, message: str | None, observe,
                                     expected: dict | None) -> None:
        """(2026-12-05 사용자 결정) 하강·회전·정밀 정렬 없이 지금 고도에서 촬영 (api.md 14.3·16.3).
        멈춤 → 사진 쪽으로 가볍게 다가가기(_nudge_over, 중심이 nudge_tol_cm 안에 한 번 들어오면 끝) → 촬영 요청.
        vision이 테두리를 '확실히'(여러 번 같은 자리) 보면 그 장을 잘라 보내고, 서버는 그 사진을 LLM에 보낸다."""
        if code is not None:
            await self.event("info", code, message)
        captured = False
        try:
            await self.b.hover()
            await self._nudge_over(observe)
            await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)
            captured = await self._inspect_capture(expected)
        finally:
            with contextlib.suppress(Exception):   # 취소(stop·착륙)·실패 때도 반드시 멈춘다
                await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)
        self.mode, self.target = "hovering", None
        if captured:
            await self.event("info", "INSPECT_DONE", "사진을 찍어 보냈습니다. 제자리에 떠 있습니다")

    async def _nudge_over(self, observe) -> str:
        """사진 쪽으로 가볍게 다가가기. 중심이 nudge_tol_cm 안에 한 번 들어오면 바로 멈춘다(머무를 필요 없음 —
        2026-12-05 실물: 2.5cm 안에 1초 머물기는 카메라 지연 때문에 ±10cm 진동만 하다 시간 초과).
        반환: "ok" / "timeout" / "lost"(관측 없음). 어느 쪽이든 그다음 촬영은 요청한다."""
        i = self.s.inspect
        t_end = time.monotonic() + i.nudge_timeout_s
        moved = [0.0, 0.0]
        seen_at = None
        vf = vr = 0.0
        t_prev = time.monotonic()
        try:
            while time.monotonic() < t_end:
                now = time.monotonic()
                moved[0] += vf * (now - t_prev)
                moved[1] += vr * (now - t_prev)
                t_prev = now
                obs = await observe()
                if obs is None or now - obs[1] > i.coast_s:
                    vf = vr = 0.0
                    if obs is None and now - (t_end - i.nudge_timeout_s) > i.coast_s:
                        return "lost"
                else:
                    p, at = obs
                    if at != seen_at:
                        seen_at, moved = at, [0.0, 0.0]
                    ef, er = p.fwd_cm - moved[0], p.right_cm - moved[1]
                    if math.hypot(ef, er) <= i.nudge_tol_cm:
                        log.info("사진 확인: 사진 중심 %.1f cm 안 — 다가가기 끝", math.hypot(ef, er))
                        return "ok"
                    vf, vr = _clamp_vec(ef * i.gain_per_s, er * i.gain_per_s, i.max_speed_cm_s)
                    vf, vr, _ = self._edge_guard(vf, vr)
                await self.b.set_velocity(vf, vr, 0.0, 0.0)
                await asyncio.sleep(i.period_s)
            log.info("사진 확인: %.0f초 안에 %.0fcm 안으로 못 다가감 — 이 자리에서 촬영 요청", i.nudge_timeout_s, i.nudge_tol_cm)
            return "timeout"
        finally:
            with contextlib.suppress(Exception):
                await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)

    async def _border_observe(self) -> tuple[PhotoRel, float] | None:
        """mode 1 관측: vision이 보낸 마지막 테두리 사진 (POST /vision/photo_rel)."""
        if self.photo_rel is None or self.photo_rel_at is None:
            return None
        return self.photo_rel, self.photo_rel_at

    def _tag_photo_rel(self, geo: dict) -> tuple[PhotoRel, float] | None:
        """mode 4 태그 기준 관측: 마지막 '측정된' 카메라 위치·방향으로 계산한 사진의 드론 기준 위치 (api.md 16.3).
        나이는 보지 않는다(받은 시각을 함께 돌려줌) — 오래된 값은 정렬 루프가 '잠깐 놓침'으로 다룬다."""
        v = self.b.vision
        fix = v.last_fix() if v is not None else None
        if fix is None or fix[2] is None:
            return None
        x, y, yaw, at = fix
        cx, cy = geo["center_cm"]
        dx, dy = cx - x, cy - y
        r = math.radians(yaw)
        fwd = dx * math.sin(r) + dy * math.cos(r)
        right = dx * math.cos(r) - dy * math.sin(r)
        p = self.b.telemetry().pos
        z = p.z_cm if p is not None else self.s.limits.default_alt_cm
        rel = (geo["axis_deg"] - yaw + 90.0) % 180.0 - 90.0
        if rel == -90.0:
            rel = 90.0
        return PhotoRel(fwd, right, z, rel, True, (cx, cy)), at

    def _make_tag_photo_observe(self, geo: dict):
        """mode 4 관측: 테두리가 태그 기준과 border_max_offset_cm 안이면 테두리, 아니면 태그 기준 (16.3)."""
        state = {"tag_only": False}

        async def observe() -> tuple[PhotoRel, float] | None:
            now = time.monotonic()
            tag_any = self._tag_photo_rel(geo)
            border_any = await self._border_observe()
            tag = tag_any if tag_any is not None and now - tag_any[1] <= self.s.tag_photo.tag_fix_max_age_s else None
            b = border_any if border_any is not None and now - border_any[1] <= self.s.inspect.lost_s else None
            if b is not None and (tag is None or math.hypot(b[0].fwd_cm - tag[0].fwd_cm, b[0].right_cm - tag[0].right_cm)
                                  <= self.s.tag_photo.border_max_offset_cm):
                return b
            if tag is not None:
                if not state["tag_only"]:
                    state["tag_only"] = True
                    log.info("mode 4: 검은 테두리를 못 찾아(또는 위치가 안 맞아) 태그 기준으로 정렬합니다")
                    await self.event("info", "PHOTO_CHECK_TAG_ONLY",
                                     f"검은 테두리를 못 찾아 {geo['anchor_tag_id']}번 태그 기준으로 정렬합니다")
                return tag
            # 둘 다 잠깐 끊김 (2026-12-02 실물: 태그 1.4초 공백에 곧바로 PHOTO_LOST) → 가장 최근 관측을 그대로 넘겨
            # 정렬 루프가 lost_s~coast_s 동안 그쪽으로 천천히 가며 기다리게 한다
            cands = [o for o in (tag_any, border_any) if o is not None]
            return max(cands, key=lambda o: o[1]) if cands else None
        return observe

    async def _inspect_align(self, alt_goal: float, t0: float, observe=None) -> str:
        """rc 속도로 사진 위에 맞춘다. 반환: "ok"(settle_s 동안 다 맞음) / "lost" / "timeout".

        관측 사이(5Hz)에는 보낸 속도만큼 드론이 움직였다고 보고 빼서 계산한다(따라가기와 같은 지연 보정).
        회전 뒤에는 옛 기수로 잰 관측을 버리고 새 관측을 기다린다."""
        i = self.s.inspect
        observe = observe or self._border_observe
        vf = vr = vz = 0.0
        moved = [0.0, 0.0, 0.0]          # 마지막 관측 뒤 드론 이동 (앞·오른쪽·위 cm)
        seen_at = None
        valid_after = -math.inf          # 이 시각 이후 관측만 쓴다 (회전하면 갱신)
        wait_from = time.monotonic()     # 쓸 관측이 없을 때 '놓침' 시간의 기준
        good_since = None
        edge_warned = False
        t_prev = time.monotonic()
        while True:
            now = time.monotonic()
            dt = now - t_prev
            t_prev = now
            moved[0] += vf * dt
            moved[1] += vr * dt
            moved[2] += vz * dt
            if now - t0 > i.align_timeout_s:
                return "timeout"
            obs = await observe()
            p, at = obs if obs is not None else (None, None)
            usable = p is not None and at is not None and at >= valid_after
            if usable and at != seen_at:
                seen_at, moved = at, [0.0, 0.0, 0.0]
            age = (now - at) if usable else math.inf
            if usable and age <= i.lost_s:
                ef, er = p.fwd_cm - moved[0], p.right_cm - moved[1]
                h = p.height_cm + moved[2]
                dist = math.hypot(ef, er)
                yaw_ok = abs(p.rel_yaw_deg) <= i.yaw_tol_deg
                near = dist <= i.descend_radius_cm
                if near and not yaw_ok:
                    # 가운데 왔으니 멈추고 긴 변에 기수를 맞춘다 (사진 중심 위에서 돌면 사진은 가운데 그대로)
                    await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)
                    vf = vr = vz = 0.0
                    log.info("사진 확인: 긴 변에 맞춰 %+.0f° 회전", p.rel_yaw_deg)
                    await self.b.rotate_by(p.rel_yaw_deg)
                    # 회전 전·중에 찍힌 화면의 값이 늦게 도착하므로 rotate_settle_s 뒤 관측부터 쓴다
                    valid_after = wait_from = time.monotonic() + i.rotate_settle_s
                    good_since = None
                    t_prev = time.monotonic()
                    continue
                if dist <= i.hold_radius_cm:
                    vf = vr = 0.0          # 충분히 가까움: rc 최소값 때문에 왔다 갔다 하지 않게 수평은 멈춤
                else:
                    vf, vr = _clamp_vec(ef * i.gain_per_s, er * i.gain_per_s, i.max_speed_cm_s)
                if near and yaw_ok:
                    ez = alt_goal - h
                    vz = max(-i.max_vz_cm_s, min(i.max_vz_cm_s, ez * i.vz_gain_per_s))
                else:
                    vz = 0.0
                good = (dist <= i.center_tol_cm and yaw_ok and abs(alt_goal - h) <= i.alt_tol_cm and p.full_view)
                if good:
                    good_since = good_since if good_since is not None else now
                    if now - good_since >= i.settle_s:
                        log.info("사진 확인: 정렬 완료 (중심 %.1f cm, 긴 변 %.1f°, 높이 %.1f cm, %.1f초)",
                                 dist, p.rel_yaw_deg, h, now - t0)
                        return "ok"
                else:
                    good_since = None
            elif usable and age <= i.coast_s:
                # 잠깐 놓침: 마지막으로 본 사진 위치 쪽으로 천천히 (높이는 그대로)
                ef, er = p.fwd_cm - moved[0], p.right_cm - moved[1]
                vf, vr = _clamp_vec(ef * i.gain_per_s, er * i.gain_per_s, i.max_speed_cm_s * i.coast_scale)
                vz = 0.0
                good_since = None
            elif not usable and now - wait_from <= i.coast_s:
                vf = vr = vz = 0.0        # 회전 직후: 제자리에서 새 관측을 기다린다
                good_since = None
            else:
                return "lost"
            vf, vr, blocked = self._edge_guard(vf, vr)
            if blocked and not edge_warned:
                await self.event("warn", "FOLLOW_EDGE", "지도 경계·비행 반경에 닿아 그 방향으로는 움직이지 않습니다")
            edge_warned = blocked
            await self.b.set_velocity(vf, vr, vz, 0.0)
            await asyncio.sleep(i.period_s)

    async def _inspect_capture(self, expected: dict | None = None) -> bool:
        """vision에 촬영을 요청하고 그 사건 보고를 기다린다 (api.md 14.3). 받았으면 True."""
        i = self.s.inspect
        self._cap_seq += 1
        cap_id = f"cap-{self._cap_seq}"
        fut = asyncio.get_running_loop().create_future()
        self._capture_waiters[cap_id] = fut
        try:
            sent = self.vision_link is not None and await (
                self.vision_link.request_capture(cap_id, expected) if expected is not None
                else self.vision_link.request_capture(cap_id))
            if sent:
                log.info("사진 확인: 촬영 요청 %s", cap_id)
                try:
                    await asyncio.wait_for(fut, i.capture_timeout_s)
                    return True
                except asyncio.TimeoutError:
                    why = f"{i.capture_timeout_s:g}초 안에 사진이 오지 않았습니다"
            else:
                why = "위치 인식 연결 프로그램(vision)이 연결되어 있지 않습니다"
        finally:
            self._capture_waiters.pop(cap_id, None)
        await self.event("warn", "PHOTO_CAPTURE_FAILED", f"사진 촬영 실패: {why}")
        return False

    async def _climb_to(self, z_goal: float) -> None:
        """rc 상하 속도로 비행 고도까지 올라간다(사진 확인 뒤). 고도를 모르면 시간으로 계산해 올라간다."""
        i = self.s.inspect
        p = self.b.telemetry().pos
        z0 = p.z_cm if p is not None else None
        dz_est = (z_goal - z0) if z0 is not None else z_goal - inspect_alt_cm(
            self.s, self.vision_link.mode if self.vision_link is not None else self.s.bridge.default_mode)
        if dz_est <= i.alt_tol_cm:
            return
        t_end = time.monotonic() + dz_est / i.max_vz_cm_s * 2.0 + 2.0
        t_blind = time.monotonic() + dz_est / i.max_vz_cm_s
        try:
            while time.monotonic() < t_end:
                p = self.b.telemetry().pos
                if p is not None:
                    if z_goal - p.z_cm <= i.alt_tol_cm:
                        break
                elif time.monotonic() >= t_blind:
                    break
                await self.b.set_velocity(0.0, 0.0, i.max_vz_cm_s, 0.0)
                await asyncio.sleep(i.period_s)
        finally:
            await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)

    async def _m_tag_photo(self, geo: dict, z: float) -> None:
        """mode 4 사진 확인 (api.md 16.3): (이륙) → 사진 위로 이동 → 테두리/태그 기준 정렬 → 30cm → 촬영 → LLM → 비행 고도 호버링."""
        i = self.s.inspect
        cx, cy = geo["center_cm"]
        await self.event("info", "PHOTO_CHECK_START",
                         f"{geo['anchor_tag_id']}번 태그 옆 사진으로 가서 확인합니다 ({cx:.0f}, {cy:.0f}) cm")
        if not self.b.telemetry().flying:
            self.mode = "taking_off"
            await self.b.takeoff()
            await self._align(z)
        self.mode, self.target = "inspecting", (cx, cy)
        expected = {"center_m": [round(cx / 100.0, 4), round(cy / 100.0, 4)],
                    "corners_m": [[round(px / 100.0, 4), round(py / 100.0, 4)] for px, py in geo["corners_cm"]],
                    "axis_deg": round(geo["axis_deg"], 2)}
        if not i.align_before_capture:
            await self.b.move_to(cx, cy, z)
            await self._capture_at_flight_alt(None, None, self._make_tag_photo_observe(geo), expected)
            return
        captured = False
        try:
            await self.b.move_to(cx, cy, z)
            t0 = time.monotonic()
            vmode = self.vision_link.mode if self.vision_link is not None else self.s.bridge.default_mode
            alt_goal = inspect_alt_cm(self.s, vmode)
            result = await self._inspect_align(alt_goal, t0, self._make_tag_photo_observe(geo))
            await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)
            if result == "ok":
                captured = await self._inspect_capture(expected)
            elif result == "lost":
                await self.event("warn", "PHOTO_LOST",
                                 f"사진도 {geo['anchor_tag_id']}번 태그 위치도 {i.coast_s:g}초 동안 못 봐서 그만두고 비행 고도로 올라갑니다")
            else:
                await self.event("warn", "INSPECT_TIMEOUT",
                                 f"{i.align_timeout_s:g}초 안에 사진 위에 맞추지 못해 그만두고 비행 고도로 올라갑니다")
            await self._climb_to(self.s.limits.default_alt_cm)
        finally:
            with contextlib.suppress(Exception):
                await self.b.set_velocity(0.0, 0.0, 0.0, 0.0)
        self.mode, self.target = "hovering", None
        if captured:
            await self.event("info", "INSPECT_DONE", "사진을 찍어 보냈습니다. 비행 고도에서 제자리에 떠 있습니다")

    async def _m_demo(self, z: float) -> None:
        """차 따라가기 시연 (api.md 17장): (이륙·초기 정렬) → 대로 위 드론 위치로 이동·호버링 → 차를 시연 출발점으로 잡고
        경로(직진 → 왼쪽 90° → 조금 더) 출발 → 드론 카메라에 차가 보이면 자동으로 따라가기 → 차 경로 끝 + end_hold_s 뒤 호버링.
        미션이라 stop·land·emergency·goto·앱 끊김 착륙이 먼저다. 끝나지 않고 취소되면 차도 세운다."""
        d = self.s.demo
        car = self.car
        hx, hy = d.drone_hover_cm
        finished = False
        try:
            await self.event("info", "DEMO_START", "시연을 시작합니다: 드론 이륙 → 대로 위 대기 → 차 출발 → 차를 보면 따라가기")
            if not self.b.telemetry().flying:
                self.mode = "taking_off"
                await self.b.takeoff()
                await self._align(z)
            self.mode, self.target = "moving", (hx, hy)
            await self.b.move_to(hx, hy, z)
            await self.b.hover()
            self.mode, self.target = "hovering", None
            await asyncio.sleep(d.hover_settle_s)
            # 차: 시연 출발점에 놓여 있다고 보고 기준점을 잡은 뒤 경로 출발
            sx, sy = d.car_start_cm
            if not car.tracker.set_start_here(sx, sy, d.car_start_yaw_deg):
                raise RuntimeError("차 엔코더 값을 아직 못 받아 차 위치를 잡을 수 없습니다 (차 연결 확인)")
            ack = await car.handle_cmd({"type": "cmd", "id": "demo-route", "cmd": "car_route",
                                        "points_cm": [list(p) for p in d.car_route_cm], "speed_mm_s": d.car_speed_mm_s})
            if not ack.get("ok"):
                raise RuntimeError(f"차 경로를 보내지 못했습니다: {ack.get('message') or ack.get('error')}")
            await self.event("info", "DEMO_CAR_STARTED", "차가 출발했습니다. 드론이 차를 기다립니다")
            # 드론 카메라에 차가 보이고, 차가 드론 밑을 지나 앞쪽 follow_when_ahead_cm 이상 나올 때까지 호버링하며 기다림.
            # (2026-12-05 실물: 차가 드론 뒤에 보이자마자 따라가니 드론이 차 뒤로 가려고 뒤로 날아가 차와 엇갈렸고,
            #  방향을 바꾸는 사이 차가 화면 앞으로 빠져나가 UGV_LOST → 앞으로만 쫓아가게 한다)
            t_end = time.monotonic() + d.detect_timeout_s
            t_go = time.monotonic()
            told_behind = False
            while True:
                if self.ugv_rel_at is not None and self.ugv_rel_at >= t_go and self.ugv_rel is not None \
                        and (self.ugv_rel_age() or 0.0) <= self.s.follow.start_max_age_s:
                    if self.ugv_rel[0] >= d.follow_when_ahead_cm:
                        break
                    if not told_behind:
                        told_behind = True
                        log.info("시연: 차가 드론 기준 앞 %.0fcm에 보임 — 앞쪽 %.0fcm 이상 나올 때까지 제자리에서 기다립니다",
                                 self.ugv_rel[0], d.follow_when_ahead_cm)
                if time.monotonic() > t_end:
                    await self.event("warn", "DEMO_FAILED",
                                     f"차가 출발한 뒤 {d.detect_timeout_s:g}초 동안 드론 카메라에 차가 보이지 않아 시연을 멈춥니다")
                    return
                await asyncio.sleep(0.1)
            await self.event("info", "DEMO_FOLLOW", "드론이 차를 발견했습니다. 따라갑니다")
            # 따라가기: 차 경로가 끝나고 end_hold_s 더 따라간 뒤 멈춘다
            route_done_at = [None]

            def stop_when() -> bool:
                if car.route_map is None and route_done_at[0] is None:
                    route_done_at[0] = time.monotonic()
                return route_done_at[0] is not None and time.monotonic() - route_done_at[0] >= d.end_hold_s
            await self._m_follow(stop_when=stop_when)
            if route_done_at[0] is not None:
                finished = True
                await self.event("info", "DEMO_DONE", "시연 완료: 차가 경로 끝에 도착했고 드론이 그 뒤에 떠 있습니다")
        finally:
            if not finished and car is not None and car.route_map is not None:
                with contextlib.suppress(Exception):   # 시연이 중간에 끝나면(정지·착륙·실패) 차도 세운다
                    await car.handle_cmd({"type": "cmd", "id": "demo-stop", "cmd": "car_stop"})
        self.mode = "hovering" if self.b.telemetry().flying else "idle"

    async def _c_demo_start(self, msg: dict) -> None:
        """차 따라가기 시연 시작 (api.md 17.1). 착지·호버링 중에만, 차 연결 필요."""
        if self.car is None:
            raise SafetyError("BAD_REQUEST", "이 서버는 차 기능이 꺼져 있어 시연을 할 수 없습니다")
        if not self.car.link.connected:
            raise SafetyError("CAR_NOT_CONNECTED", "차와 연결되지 않았습니다")
        t = self._require_connected()
        self._require_not_landing(t)
        if self.mode not in ("idle", "hovering"):
            raise SafetyError("BUSY", "착지 상태나 호버링 중에만 시연을 시작할 수 있습니다")
        z = self._default_z(t)
        hx, hy = self.s.demo.drone_hover_cm
        check_target(self.s, hx, hy, z, (t.pos.x_cm, t.pos.y_cm) if t.pos else None)
        check_battery(self.s, t.battery_pct)
        self.note_alive()
        await self._cancel_mission()
        self._disarm()
        self.mode, self.target = ("moving" if t.flying else "taking_off"), (hx, hy)
        self._start(self._m_demo(z))

    async def _c_photo_check(self, msg: dict) -> None:
        """mode 4 '사진 확인' (v0.11, api.md 16.2)."""
        if self.incident_mode != "tag_photo":
            raise SafetyError("BAD_REQUEST", "사진 확인은 mode 4(태그 옆 고정 사진)에서만 됩니다. 설정에서 mode 4를 고르세요")
        geo = self.tag_photo_geo
        if geo is None:
            raise SafetyError("BAD_REQUEST", f"태그 지도에 {self.s.tag_photo.anchor_tag_id}번 태그가 없어 사진 위치를 모릅니다")
        t = self._require_connected()
        self._require_not_landing(t)
        if self.mode == "taking_off":
            raise SafetyError("BUSY", "이륙 중입니다. 잠시 뒤 다시 보내 주세요")
        if self.mode == "inspecting":
            return   # 이미 사진 확인 중
        z = self._default_z(t)
        cx, cy = geo["center_cm"]
        check_target(self.s, cx, cy, z, (t.pos.x_cm, t.pos.y_cm) if t.pos else None)
        check_battery(self.s, t.battery_pct)
        self.note_alive()
        await self._cancel_mission()
        self._disarm()
        self.mode, self.target = ("inspecting" if t.flying else "taking_off"), (cx, cy)
        self._start(self._m_tag_photo(geo, z))

    async def _m_hover(self) -> None:
        await self.b.hover()
        self.mode = "hovering"

    # ------------------------------------------------------------------ 명령
    async def handle_cmd(self, msg: dict) -> dict:
        cmd_id = msg.get("id")
        if not isinstance(cmd_id, (str, int)) or isinstance(cmd_id, bool) or cmd_id == "":
            return make_ack(cmd_id, "BAD_REQUEST", "id(문자열)가 필요합니다")
        cmd = msg.get("cmd")
        if cmd not in COMMANDS:
            return make_ack(cmd_id, "BAD_REQUEST", f"알 수 없는 명령입니다: {cmd!r}")
        async with self._lock:
            try:
                await getattr(self, f"_c_{cmd}")(msg)
            except SafetyError as e:
                log.info("cmd %s rejected: %s", cmd, e.code)
                return make_ack(cmd_id, e.code, e.message)
        log.info("cmd %s accepted", cmd)
        return make_ack(cmd_id)

    def _require_connected(self):
        t = self.b.telemetry()
        if not t.connected:
            raise SafetyError("NOT_CONNECTED", "드론과 연결되지 않았습니다")
        return t

    def _require_not_landing(self, t) -> None:
        if self.mode == "landing":
            raise SafetyError("BUSY", "착륙 중에는 처리할 수 없습니다")
        if self.mode == "emergency" and t.flying:
            raise SafetyError("BUSY", "비상 정지 중입니다")

    async def _c_takeoff(self, msg: dict) -> None:
        t = self._require_connected()
        self._require_not_landing(t)
        if self.mode == "taking_off":
            return  # 이미 이륙 중
        if t.flying:
            return  # 이미 비행 중 → 할 일 없음
        check_battery(self.s, t.battery_pct)
        self.note_alive()
        await self._cancel_mission()
        self._disarm()
        self.mode, self.target = "taking_off", None
        self._start(self._m_takeoff())

    async def _c_goto(self, msg: dict) -> None:
        x, y = _num(msg.get("x_cm")), _num(msg.get("y_cm"))
        if x is None or y is None:
            raise SafetyError("BAD_REQUEST", "x_cm, y_cm(숫자)가 필요합니다")
        z_raw = msg.get("z_cm")
        if z_raw is None:
            z = None
        else:
            z = _num(z_raw)
            if z is None:
                raise SafetyError("BAD_REQUEST", "z_cm은 숫자여야 합니다")
        t = self._require_connected()
        if z is None:
            z = self._default_z(t)
        from_xy = (t.pos.x_cm, t.pos.y_cm) if t.pos else None
        check_target(self.s, x, y, z, from_xy)
        self._require_not_landing(t)
        if self.mode == "taking_off":
            raise SafetyError("BUSY", "이륙 중입니다. 잠시 뒤 다시 보내 주세요")
        check_battery(self.s, t.battery_pct)
        self.note_alive()
        await self._cancel_mission()
        log.info("goto 목표 (%.1f, %.1f, %.1f) cm, 현재 %s", x, y, z,
                 f"({t.pos.x_cm:.1f}, {t.pos.y_cm:.1f}, {t.pos.z_cm:.1f}) cm [{t.pos_source}]" if t.pos else "모름")
        self.target = (x, y)
        self.mode = "moving" if t.flying else "taking_off"
        self._disarm()
        self.inspect_armed = self._inspect_on()   # (v0.9) 출동하면 사진 감지를 켠다 (출동당 한 번)
        self._goto_target = (x, y)
        self._start(self._m_goto(x, y, z))

    async def _c_stop(self, msg: dict) -> None:
        t = self._require_connected()
        if self.mode == "landing":
            raise SafetyError("BUSY", "착륙 중에는 멈출 수 없습니다")
        await self._cancel_mission()
        self._disarm()
        self.target = None
        if t.flying and self.mode != "emergency":
            self.mode = "hovering"
            self._start(self._m_hover())

    async def _c_land(self, msg: dict) -> None:
        t = self._require_connected()
        if self.mode in ("landing", "emergency") or not t.flying:
            return
        await self._cancel_mission()
        self._disarm()
        self.mode, self.target = "landing", None
        self._start(self._m_land())

    async def _c_return_home(self, msg: dict) -> None:
        t = self._require_connected()
        self._require_not_landing(t)
        if not t.flying:
            await self.event("info", "ALREADY_LANDED", "착지 상태라 귀환할 필요가 없습니다")
            return
        if self.mode == "taking_off":
            raise SafetyError("BUSY", "이륙 중입니다. 잠시 뒤 다시 보내 주세요")
        z = self._default_z(t)
        await self._cancel_mission()
        self._disarm()
        self.mode, self.target = "returning", (self.s.home_x_cm, self.s.home_y_cm)
        self._start(self._m_return_home(z))

    async def _c_follow_start(self, msg: dict) -> None:
        """UGV 따라가기 시작 (v0.8). 비행(호버링) 중이고, 드론이 차 태그를 막 봤을 때만. 멈춤은 stop."""
        f = self.s.follow
        if not f.enabled:
            raise SafetyError("BAD_REQUEST", "따라가기 기능이 꺼져 있습니다 ([follow] enabled)")
        t = self._require_connected()
        self._require_not_landing(t)
        if self.mode == "taking_off":
            raise SafetyError("BUSY", "이륙 중입니다. 잠시 뒤 다시 보내 주세요")
        if not t.flying:
            raise SafetyError("NOT_FLYING", "먼저 이륙해서 드론을 차 위로 보내 주세요")
        if self.mode == "following":
            return   # 이미 따라가는 중
        age = self.ugv_rel_age()
        if age is None or age > f.start_max_age_s:
            raise SafetyError("UGV_NOT_SEEN", "드론 카메라에 차가 보이지 않습니다. 드론을 차 위로 보낸 뒤 다시 누르세요")
        check_battery(self.s, t.battery_pct)
        self.note_alive()
        await self._cancel_mission()
        self._disarm()
        self.mode, self.target = "following", None
        self._start(self._m_follow())

    async def _c_emergency(self, msg: dict) -> None:
        if msg.get("confirm") is not True:
            raise SafetyError("NOT_CONFIRMED", "비상 정지는 confirm: true가 필요합니다")
        self._require_connected()
        # 진행 중 미션 취소를 기다리지 않고 모터부터 끈다
        task, self._task = self._task, None
        if task and not task.done():
            task.cancel()
        self._disarm()
        await self.b.emergency()
        self.mode = "emergency"
        self.target = None
        await self.event("warn", "EMERGENCY_STOP", "비상 정지: 모터를 껐습니다")

    async def _c_set_vision_mode(self, msg: dict) -> None:
        """위치 추적 카메라 전환 (docs/api.md 11장). 착지(idle)·호버링 중에만.
        비상 정지 뒤 드론이 바닥에 있을 때(emergency + 착지)도 안전하므로 받는다."""
        mode = msg.get("mode")
        if mode not in VISION_MODES:
            raise SafetyError("BAD_REQUEST", f"mode는 {' | '.join(VISION_MODES)} 중 하나여야 합니다")
        if self.vision_link is None:
            raise SafetyError("BAD_REQUEST", "이 서버는 위치 추적 모드 전환을 지원하지 않습니다")
        t = self.b.telemetry()
        settled = self.mode in ("idle", "hovering") or (self.mode == "emergency" and not t.flying)
        if not settled:
            raise SafetyError("BUSY", "착지 상태나 호버링 중에만 카메라를 바꿀 수 있습니다")
        self.vision_link.set_mode(mode)

    async def _c_set_incident_mode(self, msg: dict) -> None:
        """사건 경보 모드 전환 (v0.10, api.md 15.1). 착지·호버링 중에만 (카메라 전환과 같은 조건)."""
        mode = msg.get("mode")
        if mode not in INCIDENT_MODES:
            raise SafetyError("BAD_REQUEST", f"mode는 {' | '.join(INCIDENT_MODES)} 중 하나여야 합니다")
        t = self.b.telemetry()
        settled = self.mode in ("idle", "hovering") or (self.mode == "emergency" and not t.flying)
        if not settled:
            raise SafetyError("BUSY", "착지 상태나 호버링 중에만 경보 모드를 바꿀 수 있습니다")
        self._disarm()
        if mode != self.incident_mode:
            self.alerted_tags.clear()   # 다른 모드로 바뀔 때만 초기화 (vision도 같은 규칙 — 같은 모드를 다시 고르면 그대로)
        self._incident_mode = mode
        if self.vision_link is not None and hasattr(self.vision_link, "set_incident_mode"):
            self.vision_link.set_incident_mode(mode)

    # ------------------------------------------------------------------ 감시
    async def watchdog_once(self) -> None:
        t = self.b.telemetry()
        if self._was_connected is not None and t.connected != self._was_connected:
            if t.connected:
                self.aligned = False  # 다시 연결되면 TT 방향 센서 0°가 바뀌므로 다시 정렬한다
                await self.event("info", "DRONE_CONNECTED", "드론과 연결되었습니다")
            else:
                await self.event("error", "DRONE_DISCONNECTED", "드론과 연결이 끊겼습니다")
        self._was_connected = t.connected
        if not t.connected:
            return

        silent = time.monotonic() - self.last_alive
        if t.flying and self.mode not in ("landing", "emergency") and silent > self.s.limits.link_timeout_s:
            await self.event("warn", "LINK_LOST_LANDING",
                             f"앱 연결이 {self.s.limits.link_timeout_s:g}초 이상 끊겨 자동 착륙합니다")
            async with self._lock:
                await self._cancel_mission()
                self._disarm()
                self.mode, self.target = "landing", None
                self._start(self._m_land())

        if t.flying and t.battery_pct is not None and t.battery_pct < self.s.limits.min_battery_pct:
            if not self._low_batt_warned:
                self._low_batt_warned = True
                await self.event("warn", "LOW_BATTERY",
                                 f"배터리 {t.battery_pct:.0f}%: 귀환 또는 착륙하세요")
        elif not t.flying:
            self._low_batt_warned = False

        # 드론이 스스로 내려앉은 경우 (실제 TT: 배터리 부족·15초 무명령·충돌 등 — 백엔드가 높이로 판단)
        if getattr(self.b, "self_landed", False):
            self.b.self_landed = False
            if self.mode not in ("landing", "emergency", "idle"):
                async with self._lock:
                    await self._cancel_mission()
                    self._disarm()
                    self.mode, self.target = "idle", None
                await self.event("warn", "DRONE_LANDED_ITSELF",
                                 "드론이 스스로 착륙했습니다 (배터리 부족·명령 끊김·충돌 등). 상태를 확인하세요")
        if not t.flying and not self.busy and self.mode in FLIGHT_MODES:
            self.mode = "idle"
            self.target = None

    async def watchdog_loop(self, period_s: float = 0.2) -> None:
        while True:
            try:
                await self.watchdog_once()
            except Exception:  # noqa: BLE001
                log.exception("watchdog error")
            await asyncio.sleep(period_s)

    async def shutdown(self) -> None:
        await self._cancel_mission()
