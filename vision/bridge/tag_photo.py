"""(v0.11) mode 4 `tag_photo`: 태그 옆 고정 사진 (docs/api.md 16장).

사진(바깥 17×23cm, [inspect] 크기)을 [tag_photo] anchor_tag_id 태그 인쇄물의 윗변(태그 무늬 위쪽, 태그 지도 corners_xy_m의
TL→TR 변 쪽)에 gap_cm 띄워 세로로(긴 변이 태그에서 멀어지는 방향) 붙인다 (명세 16.1).

- 사진 위치 계산 (서버와 같은 식): u = (TL·TR 가운데) − (BL·BR 가운데) 정규화,
  사진 중심 = 태그 중심 + u × (인쇄물/2 + gap + 바깥 긴 변/2), 긴 변 방향 axis_deg = u의 지도 yaw(위쪽 0°, 시계 +),
  네 모서리(바깥 테두리) = 태그에서 먼 쪽 왼쪽부터 시계 방향 TL·TR·BR·BL.
  인쇄물 크기 = 태그 지도 파일의 paper_size_m (지금 50mm).
- 연결 프로그램은 서버 photo_capture의 "expected"를 쓰고, 없으면 같은 식으로 직접 계산한 값을 쓴다 (앱 영상 표시·합성 카메라 사진도).
- 태그 기준 자르기: 그 장에서 **측정한** 드론 자세(CameraView)로 바깥 모서리 → (안쪽 13×19로 줄여) 화면에 투영 → 세로 사진으로 편다.
  위쪽 = TL·TR 변(태그에서 먼 쪽). 위에서 본 그대로라 거울상이 아니다.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .config import DemoPhoto, InspectConfig

log = logging.getLogger("bridge.tag_photo")


@dataclass(frozen=True)
class PhotoPlace:
    """사진 자리 (지도 m). corners_m = 바깥 테두리 TL, TR, BR, BL (TL·TR = 태그에서 먼 쪽 = 사진 위쪽)."""
    center_m: tuple[float, float]
    corners_m: np.ndarray        # (4,2)
    axis_deg: float              # 사진 위쪽(긴 변, 태그에서 먼 쪽)의 지도 방향 (위쪽 0°, 시계 +)
    source: str = "local"        # "server" (photo_capture.expected) / "local" (태그 지도로 직접 계산)

    def demo_photo(self) -> DemoPhoto:
        """합성 카메라에 그릴 사진 (시험 그림의 위쪽 = 태그에서 먼 쪽)."""
        return DemoPhoto(self.center_m, self.axis_deg, "")


def _yaw_of(v) -> float:
    """지도 벡터 → yaw (위쪽 0°, 시계 +)."""
    return math.degrees(math.atan2(float(v[0]), float(v[1]))) % 360


def place_from_tag(tag: dict, paper_size_m: float, gap_m: float, inspect: InspectConfig) -> PhotoPlace:
    """태그 지도 항목(center_xy_m, corners_xy_m = TL, TR, BR, BL) → 사진 자리 (명세 16.1)."""
    from .synthetic import photo_corners_m
    c = np.asarray(tag["corners_xy_m"], float).reshape(4, 2)
    u = (c[0] + c[1]) / 2 - (c[2] + c[3]) / 2
    u /= np.linalg.norm(u)
    center = np.asarray(tag["center_xy_m"], float) + u * (paper_size_m / 2 + gap_m + inspect.outer_long_m / 2)
    axis = _yaw_of(u)
    corners = photo_corners_m(center, axis, inspect.outer_short_m / 2, inspect.outer_long_m / 2)
    return PhotoPlace((float(center[0]), float(center[1])), corners, axis, "local")


def load_place(map_path: Path | str, tag_id: int, gap_cm: float, inspect: InspectConfig) -> PhotoPlace | None:
    """태그 지도 파일에서 사진 자리 계산. 태그가 없거나 파일을 못 읽으면 None."""
    try:
        doc = json.loads(Path(map_path).read_text(encoding="utf-8"))
        paper = float(doc.get("paper_size_m", doc.get("tag_size_m", 0.05) * 1.25))
        tag = next((t for t in doc["tags"] if int(t["id"]) == int(tag_id)), None)
    except (OSError, ValueError, KeyError) as e:
        log.warning("[tag_photo] 태그 지도 %s 을 읽지 못했습니다: %s", map_path, e)
        return None
    if tag is None:
        log.warning("[tag_photo] 태그 지도에 %s번 태그가 없어 사진 자리를 계산할 수 없습니다", tag_id)
        return None
    return place_from_tag(tag, paper, gap_cm / 100.0, inspect)


def parse_expected(e) -> PhotoPlace | None:
    """서버 photo_capture의 "expected" {"center_m": [x, y], "corners_m": [[x, y] × 4], "axis_deg": ..} → PhotoPlace.
    형식이 틀리면 None. axis_deg가 없으면 모서리(TL·TR 가운데 − BL·BR 가운데)로 계산한다."""
    if not isinstance(e, dict):
        return None
    try:
        center = np.asarray(e["center_m"], float).reshape(2)
        corners = np.asarray(e["corners_m"], float).reshape(4, 2)
        axis = e.get("axis_deg")
        axis = float(axis) % 360 if axis is not None else _yaw_of((corners[0] + corners[1]) / 2 - (corners[2] + corners[3]) / 2)
    except (KeyError, TypeError, ValueError):
        return None
    if not (np.isfinite(center).all() and np.isfinite(corners).all() and math.isfinite(axis)):
        return None
    return PhotoPlace((float(center[0]), float(center[1])), corners, axis, "server")


def crop_quad_m(place: PhotoPlace, inspect: InspectConfig) -> np.ndarray:
    """자를 사각형의 지도 좌표 (TL, TR, BR, BL): 안쪽 13×19 (crop_include_border면 바깥 그대로).
    모서리가 바깥 테두리이므로 사진 좌표 → 지도 변환(네 모서리)으로 안쪽을 구한다 (테두리만큼 줄임)."""
    if inspect.crop_include_border:
        return np.asarray(place.corners_m, float)
    A, B = inspect.outer_short_m / 2, inspect.outer_long_m / 2
    a, b = inspect.inner_short_m / 2, inspect.inner_long_m / 2
    rect = lambda ha, hb: np.array([[-ha, hb], [ha, hb], [ha, -hb], [-ha, -hb]], np.float32)   # noqa: E731
    H = cv2.getPerspectiveTransform(rect(A, B), np.asarray(place.corners_m, np.float32))
    return cv2.perspectiveTransform(rect(a, b).reshape(-1, 1, 2).astype(np.float64), H).reshape(4, 2)


def crop_size(inspect: InspectConfig, width_px: int) -> tuple[int, int]:
    """세로 사진 크기 (폭, 높이) — border.rectify와 같은 비율."""
    if inspect.crop_include_border:
        a, b = inspect.outer_short_m, inspect.outer_long_m
    else:
        a, b = inspect.inner_short_m, inspect.inner_long_m
    W = int(width_px)
    return W, max(2, int(round(W * b / a)))


def tag_crop(image: np.ndarray, view, place: PhotoPlace, inspect: InspectConfig, width_px: int,
             margin_px: float) -> tuple[np.ndarray | None, np.ndarray | None, str]:
    """태그 기준 자르기 → (세로 사진, 화면 사각형 px, "") 또는 (None, None, 이유).
    view = 그 장에서 측정한 드론 자세의 CameraView (위치 계산 화면 기준)."""
    if view is None:
        return None, None, "드론 자세 없음"
    px = view.project(crop_quad_m(place, inspect))
    h, w = image.shape[:2]
    if not np.isfinite(px).all():
        return None, None, "사진 자리가 카메라 뒤"
    m = margin_px
    if px[:, 0].min() < m or px[:, 1].min() < m or px[:, 0].max() > w - 1 - m or px[:, 1].max() > h - 1 - m:
        return None, None, "사진 자리가 화면 밖에 걸림"
    from .slots import rectify_to
    W, Hh = crop_size(inspect, width_px)
    return rectify_to(image, px, W, Hh), px, ""


def draw_place(img: np.ndarray, view, place: PhotoPlace) -> np.ndarray:
    """앱 영상(회전 전 화면)에 사진 자리(바깥 테두리)를 자홍색 선으로, 위쪽(태그에서 먼 변)을 굵게 그린다."""
    out = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img.copy()
    if view is None:
        return out
    px = view.project(place.corners_m)
    if not np.isfinite(px).all():
        return out
    h, w = out.shape[:2]
    if px[:, 0].max() < 0 or px[:, 1].max() < 0 or px[:, 0].min() > w or px[:, 1].min() > h:
        return out
    color = (255, 0, 255)
    pts = np.round(px).astype(np.int32)
    cv2.polylines(out, [pts.reshape(-1, 1, 2)], True, color, 1, cv2.LINE_AA)
    cv2.line(out, tuple(pts[0]), tuple(pts[1]), color, 2, cv2.LINE_AA)
    return out
