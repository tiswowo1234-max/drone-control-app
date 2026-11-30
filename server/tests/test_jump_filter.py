"""카메라 위치 튐 거르기 (2026-11-30 실물: 귀환 중 위치가 1m 넘게 튀어 드론이 엉뚱하게 계속 감)."""
import math
from dataclasses import replace

from fastapi.testclient import TestClient

from drone_server.app import create_app
from drone_server.backends.mock import MockBackend
from drone_server.models import Pose
from drone_server.positioning import DeadReckoningProvider, VisionProvider
from drone_server.settings import VisionCfg


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(**kw):
    clock = Clock()
    dr = DeadReckoningProvider(Pose(153.2, 70.2, 50, 0))
    v = VisionProvider(dr, 1.0, clock=clock, jump=VisionCfg(**kw))
    return v, dr, clock


def at(v, clock, t, x, y):
    clock.t = 1000.0 + t
    return v.submit(x, y, 0.0)


def test_first_fix_accepted_then_big_jump_ignored():
    v, dr, c = make()
    assert at(v, c, 0.0, 100, 100) is True             # 처음 값은 그냥 받는다
    assert at(v, c, 0.2, 103, 101) is True             # 작은 움직임
    assert at(v, c, 0.4, 210, 230) is False            # 1.6m 튐 → 무시
    assert "예상 위치" in v.last_reject and v.jumps_ignored == 1
    p = v.pose()
    assert (round(p.x_cm), round(p.y_cm)) == (103, 101)  # 위치는 그대로


def test_commanded_move_is_part_of_expected_position():
    v, dr, c = make()
    at(v, c, 0.0, 100, 100)
    v.begin_move()
    c.t += 3.0
    v.on_move(0, 45, 0)                                # 앞으로 45cm 이동 명령 (카메라 안 보임)
    assert at(v, c, 3.2, 101, 146) is True             # 명령대로 간 위치는 튐이 아님


def test_allowance_grows_with_time_but_is_capped():
    v, dr, c = make()                                  # 30 + 10cm/s, 최대 80
    at(v, c, 0.0, 100, 100)
    assert at(v, c, 3.0, 155, 100) is True             # 3초 뒤 55cm (허용 60)
    assert at(v, c, 30.0, 255 - 10, 100) is False      # 30초 뒤 90cm (상한 80)


def test_consistent_jump_is_accepted_after_confirmations():
    v, dr, c = make(jump_confirm=3, jump_confirm_cm=20)
    at(v, c, 0.0, 100, 100)
    assert at(v, c, 0.2, 200, 200) is False
    assert at(v, c, 0.4, 205, 198) is False
    assert at(v, c, 0.6, 203, 204) is True              # 3번 연속 일관 → 드론이 정말 거기 있다고 봄
    p = v.pose()
    assert (round(p.x_cm), round(p.y_cm)) == (203, 204)


def test_inconsistent_jumps_never_confirm():
    v, dr, c = make(jump_confirm=3)
    at(v, c, 0.0, 100, 100)
    for i, (x, y) in enumerate([(200, 200), (20, 240), (200, 200), (20, 240)]):
        assert at(v, c, 0.2 * (i + 1), x, y) is False   # 서로 다른 곳으로 튀면 계속 무시


def test_gap_between_candidates_resets_confirmation():
    v, dr, c = make(jump_confirm=3, jump_confirm_gap_s=1.0)
    at(v, c, 0.0, 100, 100)
    assert at(v, c, 0.2, 200, 200) is False
    assert at(v, c, 0.4, 202, 200) is False
    assert at(v, c, 2.0, 201, 201) is False             # 1초 넘게 끊김 → 처음부터 다시 셈


def test_disabled_and_after_clear():
    v, dr, c = make(jump_filter=False)
    at(v, c, 0.0, 100, 100)
    assert at(v, c, 0.2, 230, 230) is True              # 끄면 거르지 않음
    v2, dr2, c2 = make()
    at(v2, c2, 0.0, 100, 100)
    v2.clear()                                          # 카메라 모드 전환 뒤 첫 값은 그냥 받음
    assert at(v2, c2, 0.5, 230, 230) is True


def test_replay_2026_11_30_return_home():
    """실물 로그 재현: 태그 5번까지 정상 → 태그 0번(지도 왼쪽 위 구석)으로 튐 2번 → 태그 14·15번 연속.
    고치기 전엔 0번 위치를 믿고 계속 전진했다. 이제 0번 튐은 무시하고, 일관되게 이어진 14·15번은 받아들인다."""
    v, dr, c = make()
    seq_ok = [(0.0, 113.2, 224.5), (6.0, 120.0, 213.5), (7.2, 120.6, 205.6), (9.3, 129.0, 177.4), (10.6, 125.0, 176.0)]
    for t, x, y in seq_ok:
        assert at(v, c, t, x, y) is True
    # 17:32:01 앞으로 37cm 이동 명령 (방향 약 151°)
    v.begin_move()
    c.t = 1000.0 + 13.0
    a = math.radians(151)
    v.on_move(37 * math.sin(a), 37 * math.cos(a), 0)
    assert at(v, c, 14.5, 21.1, 246.6) is False          # 17:32:02 ID 0 → 무시
    assert at(v, c, 16.0, 31.5, 231.5) is False          # 17:32:04 ID 0 → 무시 (연속 2/3)
    p = v.pose() if v.fresh() else dr.pose()
    assert math.hypot(p.x_cm - 143, p.y_cm - 144) < 10   # 서버는 명령대로 간 위치로 계속 판단
    later = [(21.8, 56.4, 146.1), (22.3, 46.3, 145.3), (22.7, 40.0, 142.8)]   # 17:32:09~10 ID 14·15 (서로 가까움)
    results = [at(v, c, t, x, y) for t, x, y in later]
    assert results == [False, False, True]                # 3번 이어지면 받아들임


def test_pose_endpoint_reports_ignored_jump(settings):
    s = replace(settings, mock=replace(settings.mock, pos_source="vision", time_scale=1.0))
    with TestClient(create_app(s, MockBackend(s))) as client:
        assert client.post("/vision/pose", json={"x_m": 1.0, "y_m": 1.0, "ts": 1.0}).json() == {"ok": True}
        r = client.post("/vision/pose", json={"x_m": 2.3, "y_m": 2.3, "ts": 2.0}).json()
        assert r["ok"] is True and r["ignored"] == "JUMP" and "예상 위치" in r["message"]
