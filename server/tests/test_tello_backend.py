"""TelloBackend(sim/real 공통) + 시뮬레이터 좌표 보정 — Unity 없이 가짜 Tello로 검사."""
import asyncio
import math
import time
from dataclasses import replace

import pytest

from drone_server.backends.tello import TelloBackend, plan_step
from drone_server.models import BackendError, Pose
from drone_server.positioning import DeadReckoningProvider, DroneFrame, SimFrame, SimTruthProvider, VisionProvider
from drone_server.settings import SimCalibration, TelloCfg, load_settings

CAL = SimCalibration(origin_x_m=35.565, origin_z_m=-35.809, scale_cm_per_m=3.504,
                     map_x_from="-x", map_y_from="+z", rotation_deg=0.03)


class FakeSimTello:
    """Unity 시뮬레이터 흉내: go(a=오른쪽, b=전진, c=위) 시뮬레이터 cm, 세계 좌표 m."""

    def __init__(self, start=(0.0, -2.5), yaw=0.0):
        self.x, self.z = start
        self.h = 0.0
        self.yaw = yaw
        self.flying = False
        self.mode = "Grounded"
        self.calls = []

    def connect(self):
        pass

    def get_sim_debug_state(self):
        return {"bat": 90, "h": self.h, "yaw": self.yaw, "world_x": self.x, "world_z": self.z,
                "flying": self.flying, "flight_mode": self.mode}

    def takeoff(self):
        self.calls.append(("takeoff",))
        self.flying, self.h, self.mode = True, 108.0, "Flying"

    def land(self):
        self.calls.append(("land",))
        self.flying, self.h, self.mode = False, 0.0, "Grounded"

    def emergency(self):
        self.calls.append(("emergency",))
        self.flying, self.h, self.mode = False, 0.0, "Emergency"

    def go_xyz_speed(self, a, b, c, speed):
        assert all(isinstance(v, int) for v in (a, b, c, speed))
        assert max(abs(a), abs(b), abs(c)) >= 20 and all(abs(v) <= 500 for v in (a, b, c))
        self.calls.append(("go", a, b, c))
        r = math.radians(self.yaw)
        right, fwd = a / 100, b / 100
        self.x += fwd * math.sin(r) + right * math.cos(r)
        self.z += fwd * math.cos(r) - right * math.sin(r)
        self.h += c


def make_backend(tello, provider, cfg=None, frame=None):
    cfg = cfg or TelloCfg(go_axes="sim", segment_cm=200, speed_cm_s=100)

    def reset(t):
        t.x, t.z, t.h, t.mode, t.flying = 0.0, -2.5, 0.0, "Grounded", False

    return TelloBackend(name="sim", cfg=cfg, provider=provider, home=Pose(153.2, 70.2, 0),
                        make_cmd_tello=lambda: tello, make_monitor_tello=None,
                        read_state=lambda t: t.get_sim_debug_state(), sim_reset=reset,
                        frame=frame or SimFrame(CAL))


def test_calibration_corners_and_roundtrip():
    for sim, want in [((35.565, -35.809), (0, 0)), ((-35.628, -35.772), (250, 0)),
                      ((35.592, 35.697), (0, 250)), ((-35.601, 35.733), (250, 250))]:
        x, y = CAL.sim_to_map(*sim)
        assert abs(x - want[0]) < 1.5 and abs(y - want[1]) < 1.5, (sim, x, y)
    x, y = CAL.map_to_sim(*CAL.sim_to_map(3.0, -4.0))
    assert abs(x - 3.0) < 1e-9 and abs(y + 4.0) < 1e-9


def test_calibration_is_mirrored_yaw():
    # 시뮬레이터 yaw 0(+z=북) → 지도 yaw 약 0°, 시계방향 회전은 지도에서 반시계(거울 반전)
    assert abs(CAL.sim_yaw_to_map(0) - 0.03) < 0.01
    assert CAL.sim_yaw_to_map(10) < CAL.sim_yaw_to_map(0)


def test_settings_file_calibration_matches():
    c = load_settings().sim_calibration
    assert c.map_x_from == "-x" and abs(c.scale_cm_per_m - 3.5) < 0.1


def test_plan_step_identity_frame():
    cur = Pose(0, 0, 80, 0)
    (fwd, right, up), d = plan_step(cur, 30, 100, 80, 50, DroneFrame(), 0)
    assert up == 0 and fwd > right > 0 and math.hypot(fwd, right) <= 50
    assert plan_step(cur, 10, 10, 85, 50, DroneFrame(), 0) is None  # 20cm 미만 = 도착


def test_plan_step_rotated_drone():
    # 드론이 동쪽(yaw 90)을 보고 있으면 지도 +x 이동은 '전진'
    (fwd, right, up), _ = plan_step(Pose(0, 0, 80, 90), 40, 0, 80, 100, DroneFrame(), 90)
    assert fwd == 40 and right == 0


@pytest.mark.parametrize("source", ["estimate", "sim_truth"])
def test_sim_goto_reaches_map_target(source):
    async def go():
        t = FakeSimTello()
        prov = SimTruthProvider(CAL) if source == "sim_truth" else DeadReckoningProvider(Pose(0, 0, 0), SimFrame(CAL))
        b = make_backend(t, prov)
        b._start_pose = lambda raw: (lambda p: (p.update(raw), p.pose())[1])(SimTruthProvider(CAL))
        await b.connect()
        start = b.telemetry().pos
        assert abs(start.x_cm - 124.7) < 0.5 and abs(start.y_cm - 116.6) < 0.5
        await b.takeoff()
        await b.move_to(100, 60, 80)
        x, y = CAL.sim_to_map(t.x, t.z)
        assert abs(x - 100) < 1 and abs(y - 60) < 1           # 실제(시뮬) 위치
        assert abs(t.h / 100 * CAL.scale_cm_per_m - 80) < 1    # 고도도 지도 배율
        p = b.telemetry().pos
        assert abs(p.x_cm - 100) < 1 and abs(p.y_cm - 60) < 1  # 추정 위치
        assert all(max(abs(c) for c in call[1:]) <= 200 for call in t.calls if call[0] == "go")
        await b.close()
    asyncio.run(go())


def test_real_axes_use_sdk_convention():
    """실제 SDK go(x=전진, y=왼쪽): 북쪽을 보는 드론이 지도 +x(오른쪽)로 가려면 y가 음수."""
    class RealLike(FakeSimTello):
        def go_xyz_speed(self, x, y, z, speed):
            self.calls.append(("go", x, y, z))

        def get_current_state(self):
            return {"bat": 90, "h": self.h, "yaw": 0}

    async def go():
        t = RealLike()
        b = TelloBackend(name="real", cfg=TelloCfg(go_axes="sdk", segment_cm=100), provider=DeadReckoningProvider(Pose(20, 20, 0)),
                         home=Pose(20, 20, 0), make_cmd_tello=lambda: t)
        await b.connect()
        await b.takeoff()
        t.h = 80
        await asyncio.sleep(0.25)
        await b.move_to(80, 20, 80)
        assert t.calls[-1] == ("go", 0, -60, 0)
        assert abs(b.telemetry().pos.x_cm - 80) < 1e-6
        await b.close()
    asyncio.run(go())


def test_sim_height_cap():
    async def go():
        t = FakeSimTello()
        cfg = TelloCfg(go_axes="sim", segment_cm=500, speed_cm_s=100, max_height_cm=2800)
        b = make_backend(t, SimTruthProvider(CAL), cfg)
        await b.connect()
        await b.takeoff()
        await b.move_to(124, 117, 140)  # 140 cm = 시뮬 40 m → 28 m로 제한
        assert t.h <= 2800 and t.h > 2700
        await b.close()
    asyncio.run(go())


def test_land_descends_first_and_emergency_reset():
    async def go():
        t = FakeSimTello()
        cfg = TelloCfg(go_axes="sim", segment_cm=500, speed_cm_s=100, land_descend_to_cm=100)
        b = make_backend(t, SimTruthProvider(CAL), cfg)
        await b.connect()
        await b.takeoff()
        t.h = 2000
        await asyncio.sleep(0.25)
        await b.land()
        downs = [c for c in t.calls if c[0] == "go"]
        assert downs and all(c[1] == 0 and c[2] == 0 and c[3] < 0 for c in downs)
        assert t.calls[-1] == ("land",) and not b.telemetry().flying
        await b.takeoff()
        await b.emergency()
        await asyncio.sleep(0.25)
        assert t.mode == "Emergency" and not b.telemetry().flying
        await b.takeoff()  # 자동 리셋 후 이륙
        assert t.mode == "Flying" and (t.x, t.z) == (0.0, -2.5)
        await b.close()
    asyncio.run(go())


def test_cancelled_move_still_counts_flown_segment():
    """stop으로 미션이 취소돼도 이미 보낸 구간은 추정 위치에 반영돼야 한다."""
    class Slow(FakeSimTello):
        def go_xyz_speed(self, *a):
            import time
            time.sleep(0.2)
            super().go_xyz_speed(*a)

    async def go():
        t = Slow()
        prov = DeadReckoningProvider(Pose(0, 0, 0), SimFrame(CAL))
        b = make_backend(t, prov)
        b._start_pose = lambda raw: (lambda p: (p.update(raw), p.pose())[1])(SimTruthProvider(CAL))
        await b.connect()
        await b.takeoff()
        task = asyncio.create_task(b.move_to(30, 30, 80))
        await asyncio.sleep(0.3)
        task.cancel()
        await b.hover()  # 진행 중 구간이 끝날 때까지 기다림
        est = b.telemetry().pos
        x, y = CAL.sim_to_map(t.x, t.z)
        assert abs(est.x_cm - x) < 0.5 and abs(est.y_cm - y) < 0.5
        await b.close()
    asyncio.run(go())


def test_settings_validation_rejects_bad_axes():
    from drone_server.settings import validate
    s = load_settings()
    with pytest.raises(ValueError):
        validate(replace(s, sim_calibration=replace(s.sim_calibration, map_x_from="x")))


# ---------------------------------------------------------------- 착륙·정지 전 stop은 진행 중 명령이 있을 때만 (2026-11-21 실물 시험)

class InterruptibleTello(FakeSimTello):
    """실제 TT 흉내: go는 시간이 걸리고, stop이 오면 그 구간을 끊는다."""

    def __init__(self):
        super().__init__()
        import threading
        self.stopped = threading.Event()

    def get_current_state(self):
        return {"bat": 90, "h": self.h, "yaw": 0}

    def go_xyz_speed(self, x, y, z, speed):
        self.calls.append(("go", x, y, z))
        self.stopped.wait(3.0)  # stop이 올 때까지(최대 3초) 이동 중
        self.stopped.clear()


def _real_backend(t):
    stops = []

    def interrupt(tt):
        stops.append("stop")
        tt.stopped.set()

    b = TelloBackend(name="real", cfg=TelloCfg(go_axes="sdk", segment_cm=100, land_descend_to_cm=0),
                     provider=DeadReckoningProvider(Pose(20, 20, 0)), home=Pose(20, 20, 0),
                     make_cmd_tello=lambda: t, interrupt=interrupt)
    return b, stops


def test_land_while_hovering_sends_no_stop():
    async def go():
        t = InterruptibleTello()
        b, stops = _real_backend(t)
        await b.connect()
        await b.takeoff()
        assert not b.command_in_progress
        await b.hover()            # 정지 버튼: 이미 멈춰 있으면 아무것도 안 보냄
        await b.land()
        assert stops == []         # 호버링 중이면 stop 없이 바로 land
        assert t.calls[-1] == ("land",) and not b.telemetry().flying
        await b.close()
    asyncio.run(go())


def test_land_during_move_stops_first_then_lands_quickly():
    async def go():
        t = InterruptibleTello()
        b, stops = _real_backend(t)
        await b.connect()
        await b.takeoff()
        t.h = 80
        await asyncio.sleep(0.25)
        mission = asyncio.create_task(b.move_to(200, 20, 80))
        await asyncio.sleep(0.2)
        assert b.command_in_progress  # 이동 구간 진행 중
        mission.cancel()
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await b.land()
        assert stops == ["stop"]       # 진행 중이면 stop으로 끊고
        assert loop.time() - t0 < 1.5  # 구간이 끝나기(3초)를 기다리지 않고 착륙
        assert t.calls[-1] == ("land",) and not b.command_in_progress
        await b.close()
    asyncio.run(go())


# ================================================================ 속도 명령 rc (UGV 따라가기, v0.8)

class FakeRcTello(FakeSimTello):
    def send_rc_control(self, lr, fb, ud, yaw):
        assert all(isinstance(v, int) and -100 <= v <= 100 for v in (lr, fb, ud, yaw))
        self.calls.append(("rc", lr, fb, ud, yaw))


def test_set_velocity_sends_rc_and_moves_estimate():
    async def go():
        t = FakeRcTello(yaw=90.0)   # 드론이 지도 오른쪽(+x)을 봄
        prov = DeadReckoningProvider(Pose(0, 0, 0))
        b = make_backend(t, prov, cfg=TelloCfg(go_axes="sdk", rc_per_cm_s=2.0), frame=DroneFrame())
        await b.connect()
        await b.takeoff()
        p0 = prov.pose()                             # 연결할 때 home으로 맞춰진다
        await b.set_velocity(10, -5)                 # 앞 10cm/s, 왼쪽 5cm/s
        assert t.calls[-1] == ("rc", -10, 20, 0, 0)  # rc(좌우, 앞뒤, 상하, 회전) = cm/s x 2
        await asyncio.sleep(0.5)
        await b.hover()                              # 움직이던 중이면 rc 0 0 0 0
        assert t.calls[-1] == ("rc", 0, 0, 0, 0)
        p = prov.pose()
        # 0.5초 동안 앞(+x) 5cm, 왼쪽(+y) 2.5cm 움직였다고 추정
        assert p.x_cm - p0.x_cm == pytest.approx(5, abs=0.6) and p.y_cm - p0.y_cm == pytest.approx(2.5, abs=0.4)
        n = len(t.calls)
        await b.hover()                              # 이미 멈춰 있으면 아무것도 안 보냄
        assert len(t.calls) == n
        await b.set_velocity(500, 0)                 # rc 상한 100
        assert t.calls[-1] == ("rc", 0, 100, 0, 0)
        await b.land()
        assert ("rc", 0, 0, 0, 0) in t.calls[n + 1:] and t.calls[-1] == ("land",)
        await b.close()
    asyncio.run(go())


# ================================================================ 대답 유실 (2026-11-30 실물)

class NoReplyOnceTello(FakeRcTello):
    """정해진 명령은 드론이 실제로 수행하지만 대답만 빠진다 (djitellopy 시간 초과 예외)."""

    def __init__(self, *a, drop=(), **kw):
        super().__init__(*a, **kw)
        self.drop = set(drop)

    def _maybe_drop(self, name):
        if name in self.drop:
            self.drop.discard(name)
            raise RuntimeError(f"Command '{name}' was unsuccessful for 1 tries. Latest response:\t"
                               f"'Aborting command '{name}'. Did not receive a response after 12 seconds'")

    def go_xyz_speed(self, a, b, c, speed):
        super().go_xyz_speed(a, b, c, speed)      # 실제로는 움직였다
        self._maybe_drop("go")

    def rotate_clockwise(self, x):
        self.calls.append(("cw", x))
        self.yaw = (self.yaw + x) % 360
        self._maybe_drop("cw")

    def rotate_counter_clockwise(self, x):
        self.calls.append(("ccw", x))
        self.yaw = (self.yaw - x) % 360
        self._maybe_drop("ccw")


def test_move_continues_when_a_reply_is_lost():
    async def go():
        t = NoReplyOnceTello(drop={"go"})
        prov = DeadReckoningProvider(Pose(0, 0, 0))
        b = make_backend(t, prov, cfg=TelloCfg(go_axes="sim", segment_cm=50, speed_cm_s=50), frame=DroneFrame())
        await b.connect()
        await b.takeoff()
        p0 = prov.pose()
        sent = await b.move_to(p0.x_cm, p0.y_cm + 120, p0.z_cm)   # 대답이 빠진 구간이 있어도 실패하지 않고 끝까지
        gos = [c for c in t.calls if c[0] == "go"]
        assert sent == len(gos) >= 2
        # 시뮬레이터 go(a=오른쪽, b=전진): 보낸 전진 합 ≈ 120cm (대답이 빠진 구간을 다시 보냈다면 더 커진다)
        fwd = sum(c[2] for c in gos)
        assert 100 <= fwd <= 140
        p = prov.pose()
        assert p.y_cm - p0.y_cm == pytest.approx(120, abs=25)   # 추정 위치도 빠진 구간을 포함
        await b.close()
    asyncio.run(go())


def test_turn_continues_when_a_reply_is_lost():
    async def go():
        t = NoReplyOnceTello(yaw=0.0, drop={"cw"})
        prov = DeadReckoningProvider(Pose(0, 0, 0))
        b = make_backend(t, prov, cfg=TelloCfg(go_axes="sdk", face_target=True, face_settle_s=0.0, segment_cm=50),
                         frame=DroneFrame())
        await b.connect()
        await b.takeoff()
        p0 = prov.pose()
        await b.move_to(p0.x_cm + 100, p0.y_cm, p0.z_cm)        # 오른쪽 목표 → 시계 90° 회전 (대답 빠짐) 후 전진
        names = [c[0] for c in t.calls]
        assert names.count("cw") == 1 and "go" in names         # 회전은 한 번만, 그다음 계속 이동
        await b.close()
    asyncio.run(go())


def test_overdue_reply_sends_keepalive_while_waiting():
    t = FakeRcTello()
    b = make_backend(t, DeadReckoningProvider(Pose(0, 0, 0)),
                     cfg=TelloCfg(go_axes="sdk", keepalive_s=5.0, stuck_keepalive_s=10.0), frame=DroneFrame())
    b._cmd, b._flying = t, True
    b._in_flight = 1
    b._cmd_started_t = time.monotonic() - 3.0
    b._maybe_keepalive()
    assert ("rc", 0, 0, 0, 0) not in t.calls                  # 3초: 아직 정상 대기
    b._cmd_started_t = time.monotonic() - 11.0
    b._maybe_keepalive()
    assert t.calls[-1] == ("rc", 0, 0, 0, 0)                  # 11초째 대답 없음 → 기다리는 중에도 보냄
    n = len(t.calls)
    b._maybe_keepalive()
    assert len(t.calls) == n                                  # 곧바로 또 보내지는 않음 (keepalive_s 간격)
    b._stuck_ka_at -= 6.0
    b._maybe_keepalive()
    assert len(t.calls) == n + 1
    b2 = make_backend(t, DeadReckoningProvider(Pose(0, 0, 0)), cfg=TelloCfg(go_axes="sdk", keepalive_s=5.0),
                      frame=DroneFrame())
    b2._cmd, b2._flying, b2._in_flight, b2._cmd_started_t = t, True, 1, time.monotonic() - 30
    b2._maybe_keepalive()
    assert len(t.calls) == n + 1                              # 끄면(0) 보내지 않음 (sim 기본)



def test_keepalive_while_takeoff_reply_is_late_only_if_airborne():
    """2026-12-05 로그: takeoff 대답이 빠진 채 드론은 떴고, 20초 기다리는 동안 유지 신호가 없어 17~19초에 스스로 착륙
    → 이륙 대답을 기다리는 중이라도 높이가 takeoff_verify_cm 이상이면 유지 신호를 보낸다."""
    t = FakeRcTello()
    b = make_backend(t, DeadReckoningProvider(Pose(0, 0, 0)),
                     cfg=TelloCfg(go_axes="sdk", keepalive_s=5.0, stuck_keepalive_s=10.0, takeoff_verify_cm=30.0),
                     frame=DroneFrame())
    b._cmd, b._flying, b._taking_off, b._in_flight = t, False, True, 1
    b._cmd_started_t = time.monotonic() - 11.0
    b._raw = {"tof": 10, "h": 0}
    b._maybe_keepalive()
    assert ("rc", 0, 0, 0, 0) not in t.calls                  # 아직 바닥 → 보내지 않음
    b._raw = {"tof": 82, "h": 70}
    b._maybe_keepalive()
    assert t.calls[-1] == ("rc", 0, 0, 0, 0)                  # 떠 있고 대답 11초째 없음 → 보냄
    b._taking_off, b._stuck_ka_at = False, None
    n = len(t.calls)
    b._maybe_keepalive()
    assert len(t.calls) == n                                  # 이륙 대기도 비행도 아니면 보내지 않음


# ================================================================ 씹힌 명령 한 번 더 (수행 안 됐을 때만)

class LostCmdTello(FakeRcTello):
    """명령이 '씹힘'(드론이 수행 안 하고 대답도 없음) 또는 '대답만 빠짐'(수행은 함)을 흉내.
    sdk 축(go x=전진, y=왼쪽), 지도와 같은 좌표(yaw 0 = 지도 위쪽)에서 위치(tx, ty)를 움직이고 카메라 위치를 보낸다."""

    def __init__(self, vision=None, swallow=(), reply_lost=(), **kw):
        super().__init__(**kw)
        self.vision, self.swallow, self.reply_lost = vision, list(swallow), list(reply_lost)
        self.tx, self.ty = 100.0, 100.0

    def _fail(self, name):
        time.sleep(0.6)   # 실제로는 대답을 12초 기다린 뒤 실패한다 — 그동안 상태(방향 센서)가 새로 들어온다
        raise RuntimeError(f"Command '{name}' was unsuccessful for 1 tries. Latest response:\t"
                           f"'Aborting command '{name}'. Did not receive a response after 12 seconds'")

    def _camera(self):
        if self.vision is not None:
            self.vision.submit(self.tx, self.ty, self.yaw)

    def _do(self, name, action):
        if name in self.swallow:          # 씹힘: 수행 안 함
            self.swallow.remove(name)
            self.calls.append((name + "-swallowed",))
            self._camera()
            self._fail(name)
        action()
        self._camera()
        if name in self.reply_lost:       # 수행했지만 대답만 빠짐
            self.reply_lost.remove(name)
            self._fail(name)

    def go_xyz_speed(self, x, y, z, speed):
        def act():
            self.calls.append(("go", x, y, z))
            r = math.radians(self.yaw)
            fwd, right = x, -y
            self.tx += fwd * math.sin(r) + right * math.cos(r)
            self.ty += fwd * math.cos(r) - right * math.sin(r)
            self.h += z
        self._do("go", act)

    def rotate_clockwise(self, deg):
        self._do("cw", lambda: (self.calls.append(("cw", deg)), setattr(self, "yaw", (self.yaw + deg) % 360)))

    def rotate_counter_clockwise(self, deg):
        self._do("ccw", lambda: (self.calls.append(("ccw", deg)), setattr(self, "yaw", (self.yaw - deg) % 360)))


class LostTakeoffTello(FakeRcTello):
    """이륙은 하지만(높이가 오름) 대답이 빠짐 / 또는 아예 안 뜨고 대답도 없음."""

    def __init__(self, lifts=True, **kw):
        super().__init__(**kw)
        self.lifts = lifts

    def takeoff(self):
        self.calls.append(("takeoff",))
        if self.lifts:
            self.flying, self.h, self.mode = True, 72.0, "Flying"
        time.sleep(0.2)
        raise RuntimeError("Command 'takeoff' was unsuccessful for 1 tries. Latest response:	"
                           "'Aborting command 'takeoff'. Did not receive a response after 20 seconds'")


@pytest.mark.parametrize("lifts", [True, False])
def test_takeoff_with_lost_reply_checks_height(lifts, caplog):
    caplog.set_level("WARNING", logger="drone_server.tello")

    async def go():
        t = LostTakeoffTello(lifts=lifts)
        b = make_backend(t, DeadReckoningProvider(Pose(0, 0, 0)), cfg=TelloCfg(go_axes="sdk", takeoff_verify_cm=30.0),
                         frame=DroneFrame())
        await b.connect()
        if lifts:
            await b.takeoff()                                   # 떠 있으니 이륙 성공으로 보고 계속
            assert b._flying and [c[0] for c in t.calls].count("takeoff") == 1   # 다시 보내지 않음
        else:
            with pytest.raises(BackendError):
                await b.takeoff()                               # 안 떴으면 실패 그대로
            assert not b._flying
        await b.close()
    asyncio.run(go())
    assert ("이륙한 것으로 보고 계속" in caplog.text) is lifts


def _lost_backend(t, provider, **cfg):
    return make_backend(t, provider, cfg=TelloCfg(go_axes="sdk", segment_cm=50, speed_cm_s=50, face_settle_s=0.0, **cfg),
                        frame=DroneFrame())


def test_swallowed_turn_is_sent_again_once(caplog):
    caplog.set_level("WARNING", logger="drone_server.tello")

    async def go():
        t = LostCmdTello(swallow=["cw"], yaw=0.0)
        b = _lost_backend(t, DeadReckoningProvider(Pose(0, 0, 0)), face_target=True)
        await b.connect()
        await b.takeoff()
        p0 = b.provider.pose()
        await b.move_to(p0.x_cm + 100, p0.y_cm, p0.z_cm)       # 오른쪽 목표 → cw 90 (첫 번째 씹힘)
        names = [c[0] for c in t.calls]
        assert names.count("cw-swallowed") == 1 and names.count("cw") == 1   # 한 번 더 보내 실제로 한 번 돎
        assert t.yaw == pytest.approx(90, abs=1)
        await b.close()
    asyncio.run(go())
    assert "방향이 그대로 → 한 번 더 보냅니다" in caplog.text


def test_turn_with_only_reply_lost_is_not_sent_again(caplog):
    caplog.set_level("WARNING", logger="drone_server.tello")

    async def go():
        t = LostCmdTello(reply_lost=["cw"], yaw=0.0)
        b = _lost_backend(t, DeadReckoningProvider(Pose(0, 0, 0)), face_target=True)
        await b.connect()
        await b.takeoff()
        p0 = b.provider.pose()
        await b.move_to(p0.x_cm + 100, p0.y_cm, p0.z_cm)
        assert [c[0] for c in t.calls].count("cw") == 1          # 돌았으니 다시 보내지 않음 (두 번 돌기 방지)
        assert t.yaw == pytest.approx(90, abs=1)
        await b.close()
    asyncio.run(go())
    assert "방향이 바뀌어 돌았다고 보고" in caplog.text


@pytest.mark.parametrize("lost", ["swallow", "reply_lost"])
def test_inspect_rotate_by_uses_the_same_lost_reply_check(lost, caplog):
    """사진 확인 회전(rotate_by, api.md 14.3)도 대답이 빠지면 방향 센서로 확인: 씹혔으면 한 번 더, 돌았으면 다시 안 보냄."""
    caplog.set_level("WARNING", logger="drone_server.tello")

    async def go():
        t = LostCmdTello(yaw=0.0, **{lost: ["ccw"]})
        b = _lost_backend(t, DeadReckoningProvider(Pose(0, 0, 0)))
        await b.connect()
        await b.takeoff()
        await b.rotate_by(-30.0)
        assert [c[0] for c in t.calls].count("ccw") == 1     # 실제로 딱 한 번 돎
        assert t.yaw == pytest.approx(330, abs=1)
        await b.close()
    asyncio.run(go())
    assert ("한 번 더 보냅니다" in caplog.text) == (lost == "swallow")


def test_swallowed_move_is_sent_again_when_camera_shows_no_motion(caplog):
    caplog.set_level("WARNING", logger="drone_server.tello")

    async def go():
        v = VisionProvider(DeadReckoningProvider(Pose(100, 100, 0)), 1.0)
        t = LostCmdTello(vision=v, swallow=["go"])
        b = _lost_backend(t, v, face_target=False)
        await b.connect()
        await b.takeoff()
        t._camera()
        await b.move_to(100, 200, 0)                            # 위로 100cm (첫 구간 씹힘)
        gos = [c for c in t.calls if c[0] == "go"]
        assert [c for c in t.calls if c[0] == "go-swallowed"] == [("go-swallowed",)]
        assert sum(c[1] for c in gos) == pytest.approx(100, abs=20)   # 씹힌 구간을 다시 보내 결국 100cm
        assert t.ty == pytest.approx(200, abs=20)
        await b.close()
    asyncio.run(go())
    assert "한 번 더 보냅니다" in caplog.text


def test_move_with_only_reply_lost_is_not_sent_again(caplog):
    caplog.set_level("WARNING", logger="drone_server.tello")

    async def go():
        v = VisionProvider(DeadReckoningProvider(Pose(100, 100, 0)), 1.0)
        t = LostCmdTello(vision=v, reply_lost=["go"])
        b = _lost_backend(t, v, face_target=False)
        await b.connect()
        await b.takeoff()
        t._camera()
        await b.move_to(100, 200, 0)
        gos = [c for c in t.calls if c[0] == "go"]
        assert sum(c[1] for c in gos) == pytest.approx(100, abs=20)   # 다시 보냈다면 150cm 이상
        assert t.ty == pytest.approx(200, abs=20)
        await b.close()
    asyncio.run(go())
    assert "움직여 갔다고 보고" in caplog.text and "한 번 더" not in caplog.text
