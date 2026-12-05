"""합성 카메라 (명세 12장): 드론 참값 위치에서 조원 지도 그림을 보이는 대로 그린다.

- tt_down: 흑백 320×240 (조원 sim_camera.render 그대로 — 흐림·잡음·JPEG 등 열화 포함)
- esp32  : 컬러 esp32_width×esp32_height (sim_camera.render와 같은 원근 변환, 컬러용 가벼운 열화)
지도 그림: 조원 data/maps/map_with_photos(_gray).png (AprilTag + 슬롯 사진). 사진 없는 판은 --synthetic-map tags.
(v0.9) [[demo_photos]]: 검은 테두리 사진(바깥 17×23cm)을 지도 그림에 직접 그려 넣는다 → 흑백·컬러, 원근·열화가 실물처럼 같이 적용된다.
(v0.11) 시험용 화면 열화 tone=(검정, 흰색): 0→검정, 255→흰색 값으로 펴서 자동 노출·반사로 검정이 회색이 된 화면을 흉내 낸다
        (--synthetic-tone 110 245 → 인쇄 검정 30이 약 123, 흰 종이 235가 약 239). 밝기 보정(명세 16.4) 시험용.
        print_black: 인쇄 검정 밝기 (시험에서 테두리를 지우려면 바닥과 같은 밝기로).
"""
from __future__ import annotations

import math
import threading

import cv2
import numpy as np

from . import teammate  # noqa: F401  (sys.path)
from .geometry import CameraView, look_down, pinhole_K

import sim_camera  # 조원 incident_detection/localization/sim_camera.py
from camera_model import CameraModel
from image_io import read_image

FLOOR_BGR = (sim_camera.FLOOR_GRAY,) * 3


PRINT_BLACK = 30          # 인쇄된 검은 테두리 밝기 (조명 아래 실제 검정은 0이 아니다)
PICTURE_PAPER = 235       # 시험 그림 바탕 (흰 종이)


def demo_picture(index: int = 0, w: int = 260, h: int = 380) -> np.ndarray:
    """[[demo_photos]] image가 비어 있을 때 그리는 시험 그림 (컬러, 세로로 긴 사진, 위쪽 = 하늘).
    건물 + 불꽃 + 연기 + 글자 'TEST n' + 위쪽 표시 'UP'. 위아래·좌우가 구별되게 비대칭으로 그린다."""
    img = np.full((h, w, 3), PICTURE_PAPER, np.uint8)
    for y in range(h // 2):   # 하늘 (위쪽만, 위가 더 파랗게)
        k = y / (h / 2)
        img[y] = (235, int(200 + 30 * k), int(170 + 60 * k))
    cv2.rectangle(img, (0, h // 2), (w, h), (120, 150, 120), -1)                     # 땅
    bx0, by0, bx1, by1 = int(w * 0.12), int(h * 0.30), int(w * 0.62), int(h * 0.72)  # 건물 (왼쪽으로 치우침)
    cv2.rectangle(img, (bx0, by0), (bx1, by1), (150, 150, 160), -1)
    for r in range(3):
        for c in range(3):
            x = bx0 + 12 + c * (bx1 - bx0 - 24) // 3
            y = by0 + 14 + r * (by1 - by0 - 28) // 3
            cv2.rectangle(img, (x, y), (x + 18, y + 22), (90, 70, 50), -1)
    # 불꽃 (건물 오른쪽 위) + 연기
    fx, fy = int(w * 0.62), int(h * 0.30)
    flame = np.array([[fx - 30, fy + 10], [fx - 10, fy - 50], [fx + 2, fy - 20], [fx + 18, fy - 70],
                      [fx + 30, fy - 15], [fx + 42, fy - 40], [fx + 40, fy + 10]], np.int32)
    cv2.fillPoly(img, [flame], (0, 90, 240), cv2.LINE_AA)
    core = ((flame - [fx, fy + 10]) * 0.55 + [fx + 4, fy + 8]).astype(np.int32)
    cv2.fillPoly(img, [core], (0, 200, 255), cv2.LINE_AA)
    for k, (dx, dy, r) in enumerate(((0, -90, 26), (22, -125, 32), (48, -160, 36))):
        g = 110 - 10 * k
        cv2.circle(img, (fx + dx, fy + dy), r, (g, g, g + 5), -1, cv2.LINE_AA)
    cv2.putText(img, f"TEST {index + 1}", (int(w * 0.08), int(h * 0.90)), cv2.FONT_HERSHEY_SIMPLEX, 1.3,
                (20, 20, 20), 3, cv2.LINE_AA)
    cv2.putText(img, "UP", (int(w * 0.06), int(h * 0.10)), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (30, 30, 30), 2, cv2.LINE_AA)
    return img


def photo_corners_m(center_m, long_axis_deg: float, half_short: float, half_long: float) -> np.ndarray:
    """사진 네 모서리 지도 좌표 (m): 사진의 TL, TR, BR, BL (위쪽 = long_axis_deg 방향, 지도 위쪽 0°·시계 +)."""
    t = math.radians(long_axis_deg)
    f = np.array([math.sin(t), math.cos(t)])     # 사진 위쪽
    r = np.array([math.cos(t), -math.sin(t)])    # 사진 오른쪽 (위에서 볼 때)
    c = np.asarray(center_m, float)
    return np.array([c - r * half_short + f * half_long, c + r * half_short + f * half_long,
                     c + r * half_short - f * half_long, c - r * half_short - f * half_long])


def _coverage(quad_px: np.ndarray, w: int, h: int, ss: int = 4) -> np.ndarray:
    """사각형이 덮는 비율(0~1) — 4배로 그려서 줄여 경계 픽셀은 부분 값."""
    m = np.zeros((h * ss, w * ss), np.uint8)
    cv2.fillConvexPoly(m, np.round((quad_px + 0.5) * ss - 0.5).astype(np.int32), 255, cv2.LINE_8)
    return cv2.resize(m, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255


def paint_photos(img: np.ndarray, size_m: float, px_per_m: float, photos, inspect,
                 print_black: float = PRINT_BLACK) -> np.ndarray:
    """지도 그림(원본 해상도, 흑백 또는 컬러)에 검은 테두리 사진을 그려 넣는다 (바닥에 평평하게 놓인 인쇄물)."""
    from image_io import read_image
    color = img.ndim == 3
    H_img, W_img = img.shape[:2]

    def to_px(xy):
        xy = np.asarray(xy, float)
        return np.c_[xy[:, 0] * px_per_m - 0.5, (size_m - xy[:, 1]) * px_per_m - 0.5]

    for i, ph in enumerate(photos):
        outer = to_px(photo_corners_m(ph.center_m, ph.long_axis_deg, inspect.outer_short_m / 2, inspect.outer_long_m / 2))
        inner = to_px(photo_corners_m(ph.center_m, ph.long_axis_deg, inspect.inner_short_m / 2, inspect.inner_long_m / 2))
        x0, y0 = np.floor(outer.min(axis=0)).astype(int) - 2
        x1, y1 = np.ceil(outer.max(axis=0)).astype(int) + 3
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W_img, x1), min(H_img, y1)
        if x1 <= x0 or y1 <= y0:
            continue
        rw, rh = x1 - x0, y1 - y0
        off = np.array([x0, y0], float)
        pic = None
        path = ph.image_path()
        if path is not None:
            pic = read_image(path, cv2.IMREAD_COLOR)
            if pic is None:
                import logging
                logging.getLogger("bridge.synthetic").warning("[demo_photos] 그림 %s 을 읽지 못해 시험 그림을 씁니다", path)
            elif pic.shape[1] > pic.shape[0]:
                pic = cv2.rotate(pic, cv2.ROTATE_90_COUNTERCLOCKWISE)   # 가로 사진은 세로로 (위쪽 = 원래 오른쪽)
        if pic is None:
            pic = demo_picture(i)
        if not color:
            pic = cv2.cvtColor(pic, cv2.COLOR_BGR2GRAY)
        ph_h, ph_w = pic.shape[:2]
        src = np.array([[0, 0], [ph_w, 0], [ph_w, ph_h], [0, ph_h]], np.float32) - 0.5
        Hm = cv2.getPerspectiveTransform(src, (inner - off).astype(np.float32))
        warped = cv2.warpPerspective(pic, Hm, (rw, rh), flags=cv2.INTER_AREA,
                                     borderMode=cv2.BORDER_REPLICATE).astype(np.float32)
        a_out, a_in = _coverage(outer - off, rw, rh), _coverage(inner - off, rw, rh)
        if color:
            a_out, a_in = a_out[..., None], a_in[..., None]
        f = img[y0:y1, x0:x1].astype(np.float32)
        f = f * (1 - a_out) + print_black * a_out
        f = f * (1 - a_in) + warped * a_in
        img[y0:y1, x0:x1] = np.clip(f + 0.5, 0, 255).astype(np.uint8)
    return img


class MapScene:
    """지도 그림 피라미드 (흑백·컬러를 처음 쓸 때 한 번씩 읽는다).
    photos: [[demo_photos]] (config.DemoPhoto 목록), inspect: [inspect] 크기 — 둘 다 주면 지도에 검은 테두리 사진을 그린다.
    print_black: 인쇄 검정 밝기 (시험용)."""

    def __init__(self, size_m: float, kind: str = "photos", extra: bool = False, photos=(), inspect=None,
                 print_black: float = PRINT_BLACK):
        if kind not in ("photos", "tags"):
            raise ValueError("synthetic map은 photos 또는 tags")
        self.size_m, self.kind, self.extra = size_m, kind, extra  # extra: 슬롯 보드 태그가 그려진 그림
        self.photos = tuple(photos) if inspect is not None else ()
        self.inspect = inspect
        self.print_black = float(print_black)
        self._levels: dict[bool, list[np.ndarray]] = {}
        self._lock = threading.Lock()

    def levels(self, color: bool) -> list[np.ndarray]:
        with self._lock:
            if color not in self._levels:
                name = f"map_with_{self.kind}" + ("" if color else "_gray") + ".png"
                path = teammate.map_file(name, self.extra)
                img = read_image(path, cv2.IMREAD_COLOR if color else cv2.IMREAD_GRAYSCALE)
                if img is None:
                    raise FileNotFoundError(path)
                if self.photos:
                    img = paint_photos(img.copy(), self.size_m, img.shape[1] / self.size_m, self.photos, self.inspect,
                                       self.print_black)
                levels = [img]
                while min(levels[-1].shape[:2]) > 600:
                    levels.append(cv2.resize(levels[-1], None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA))
                self._levels[color] = levels
            return self._levels[color]


def apply_tone(img: np.ndarray, tone: tuple[float, float] | None) -> np.ndarray:
    """(v0.11) 화면 밝기 범위를 (검정, 흰색)으로 줄인다: 0 → tone[0], 255 → tone[1] (자동 노출·반사로 검정이 뜬 화면 흉내)."""
    if not tone:
        return img
    lo, hi = tone
    return np.clip(lo + img.astype(np.float32) * ((hi - lo) / 255.0) + 0.5, 0, 255).astype(np.uint8)


class SyntheticCamera:
    def __init__(self, scene: MapScene, width: int, height: int, hfov_deg: float, color: bool,
                 seed: int | None = None, degrade: bool = True, tone: tuple[float, float] | None = None):
        self.scene, self.width, self.height, self.color = scene, width, height, color
        self.tone = tuple(map(float, tone)) if tone else None   # (v0.11) (검정, 흰색) 화면 밝기 범위 — 노출 흉내
        self.K = pinhole_K(width, height, hfov_deg)
        self.hfov_deg = hfov_deg
        self.rng = np.random.default_rng(seed)
        self.degrade = degrade

    def view(self, x: float, y: float, z: float, yaw_deg: float, tilt_deg: float = 0.0) -> CameraView:
        R, t = look_down(x, y, z, yaw_deg, tilt_deg)
        return CameraView(self.K, np.zeros(5), R, t, self.width, self.height)

    def render(self, x: float, y: float, z: float, yaw_deg: float, tilt_deg: float = 0.0) -> np.ndarray:
        """yaw_deg = 명세 yaw(지도 위쪽 기준 시계). 결과: 흑백 (H,W) 또는 컬러 BGR (H,W,3)."""
        R, t = look_down(x, y, z, yaw_deg, tilt_deg)
        if not self.color:
            levels = self.scene.levels(False)
            sc = sim_camera.Scene(levels, self.scene.size_m, None, [])
            cam = CameraModel(self.K, np.zeros(5), self.width, self.height, "synthetic", self.hfov_deg)
            img = sim_camera.render(sc, cam, R, t, self.rng, sim_camera.Degrade() if self.degrade else None)
        else:
            img = self._render_color(R, t)
        return apply_tone(img, self.tone)

    def _render_color(self, R, t) -> np.ndarray:
        # sim_camera.render와 같은 원근 변환 (컬러 3채널)
        levels = self.scene.levels(True)
        px_per_mm = sim_camera.PX_PER_MM
        center = -R.T @ t
        gsd = center[2] / max(R[2] @ np.array([0, 0, -1.0]), 0.3) / self.K[0, 0]
        plane_m = 1 / (px_per_mm * 1000)
        level = int(np.clip(math.floor(math.log2(max(gsd / 2 / plane_m, 1))), 0, len(levels) - 1))
        img_l = levels[level]
        s = px_per_mm * 1000 / 2 ** level
        size_m = self.scene.size_m
        to_map = np.array([[1 / s, 0, 0.5 / s], [0, -1 / s, size_m - 0.5 / s], [0, 0, 1]])
        ss = 2
        k = self.K.copy()
        k[:2, :2] *= ss
        k[0, 2], k[1, 2] = (k[0, 2] + 0.5) * ss - 0.5, (k[1, 2] + 0.5) * ss - 0.5
        hom = k @ np.c_[R[:, 0], R[:, 1], t] @ to_map
        img = cv2.warpPerspective(img_l, hom, (self.width * ss, self.height * ss), flags=cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_CONSTANT, borderValue=FLOOR_BGR)
        img = cv2.resize(img, (self.width, self.height), interpolation=cv2.INTER_AREA)
        if not self.degrade:
            return img
        f = cv2.GaussianBlur(img.astype(np.float32), (0, 0), self.rng.uniform(0.4, 0.8))
        f = f * self.rng.uniform(0.9, 1.05) + self.rng.normal(0, 2.0, f.shape)
        img = np.clip(f, 0, 255).astype(np.uint8)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return cv2.imdecode(buf, cv2.IMREAD_COLOR)
