"""(v0.10) mode 3 경보 태그 (docs/api.md 15.3).

화면 **전체**에서 읽은 AprilTag 중 `[incident] alert_tag_ids`(서버 incident_mode 메시지로 바뀜)가 있으면 사건으로 보고한다.
- 위치 계산용 가운데 영역 제한(`[bridge] tt_tag_roi`)과 무관: tt_down은 위치 계산이 찾은 전체 태그 목록(PoseResult.tags),
  esp32는 위치 계산이 태그 목록을 주지 않으므로 이 모듈이 화면에서 직접 찾는다(ugv.py와 같은 OpenCV aruco 설정).
- 같은 태그는 `[incident] report_cooldown_s`에 한 번만. 모드를 바꾸면(reset) 기록을 비운다.
- 태그 지도 위치(중심) = 조원 apriltag_map.json의 center_xy_m (위치 계산과 같은 파일, [bridge] extra_tags 반영).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("bridge.alert")

ARUCO_DICT = cv2.aruco.DICT_APRILTAG_36h11   # 지도 태그 tag36h11 (ugv.py와 같음)
OVERLAY_HOLD_S = 0.5                         # 앱 영상에 경보 태그를 그리는 시간 (마지막으로 본 뒤)


def load_tag_centers(path: Path | str) -> dict[int, tuple[float, float]]:
    """apriltag_map.json → {id: (x_m, y_m)} (지도 왼쪽 아래 원점, m)."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    return {int(t["id"]): (float(t["center_xy_m"][0]), float(t["center_xy_m"][1])) for t in doc["tags"]}


@dataclass
class AlertSeen:
    """한 장에서 본 경보 태그 (앱 영상 표시용)."""
    t: float                                   # 화면 시각 (time.monotonic 기준)
    tags: list = field(default_factory=list)   # [(id, (4,2) 화면 픽셀 — 위치 계산 화면 기준, 회전 전)]

    @property
    def ids(self) -> list[int]:
        return sorted({i for i, _ in self.tags})


class TagAlert:
    def __init__(self, tag_centers: dict[int, tuple[float, float]], alert_ids, cooldown_s: float):
        self.centers = dict(tag_centers)
        self.cooldown_s = float(cooldown_s)
        self.ids: tuple[int, ...] = ()
        self.last_sent: dict[int, float] = {}
        self._detector = None
        self.set_ids(alert_ids)

    def set_ids(self, ids) -> None:
        self.ids = tuple(int(i) for i in ids)
        missing = [i for i in self.ids if i not in self.centers]
        if missing:
            log.warning("[경보 태그] 지도 파일에 없는 태그 번호 %s — 보이면 알리지만 지도 위치는 보내지 않습니다", missing)

    def reset(self) -> None:
        """모드 전환: '이미 알린 태그' 기록을 비운다."""
        self.last_sent.clear()

    def detect(self, image: np.ndarray) -> list[tuple[int, np.ndarray]]:
        """화면 전체에서 AprilTag 찾기 (위치 계산이 태그 목록을 주지 않는 esp32 모드용)."""
        if self._detector is None:
            params = cv2.aruco.DetectorParameters()
            params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
            self._detector = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(ARUCO_DICT), params)
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        corners, ids, _ = self._detector.detectMarkers(gray)
        if ids is None:
            return []
        return [(int(i), c.reshape(4, 2).astype(float)) for i, c in zip(ids.ravel(), corners)]

    def frame_tags(self, image: np.ndarray, tags) -> list[tuple[int, np.ndarray]]:
        """tags = 위치 계산이 찾은 전체 태그(.id, .corners), None이면 화면에서 직접 찾는다."""
        if tags is None:
            return self.detect(image)
        return [(int(tg.id), np.asarray(tg.corners, float).reshape(4, 2)) for tg in tags]

    def seen(self, found, t: float) -> AlertSeen:
        """이 장에서 본 경보 태그만 고른다."""
        return AlertSeen(t, [(i, c) for i, c in found if i in self.ids])

    def due(self, seen: AlertSeen, t: float) -> list[int]:
        """지금 보고할 태그 번호 (같은 태그는 cooldown_s에 한 번). 고른 태그는 보낸 것으로 기록한다."""
        out = []
        for i in seen.ids:
            last = self.last_sent.get(i)
            if last is None or t - last >= self.cooldown_s:
                self.last_sent[i] = t
                out.append(i)
        return out

    def center(self, tag_id: int) -> tuple[float, float] | None:
        return self.centers.get(tag_id)


def draw_overlay(img: np.ndarray, seen: AlertSeen) -> np.ndarray:
    """앱 영상(회전 전 화면)에 경보 태그를 빨간 굵은 사각형으로 표시."""
    out = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img.copy()
    for _, c in seen.tags:
        pts = np.round(np.asarray(c, float)).astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(out, [pts], True, (0, 0, 255), 3, cv2.LINE_AA)
    return out


def overlay_text(img: np.ndarray, seen: AlertSeen | None, row: int = 0) -> np.ndarray:
    """회전·축소한 뒤의 앱 화면 왼쪽 위 row번째 줄 (영문, cv2.putText는 한글이 안 됨). 못 봤으면 "ALERT TAG --"."""
    out = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img.copy()
    if seen is not None and seen.tags:
        txt, color = "ALERT TAG " + ",".join(str(i) for i in seen.ids), (0, 0, 255)
    else:
        txt, color = "ALERT TAG --", (200, 200, 200)
    font, scale = cv2.FONT_HERSHEY_SIMPLEX, 0.45
    (tw, th), base = cv2.getTextSize(txt, font, scale, 1)
    y0 = 2 + row * (th + base + 8)
    cv2.rectangle(out, (2, y0), (8 + tw, y0 + 6 + th + base), (0, 0, 0), -1)
    cv2.putText(out, txt, (5, y0 + 3 + th), font, scale, color, 1, cv2.LINE_AA)
    return out
