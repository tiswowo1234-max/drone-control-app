"""검은 테두리 사진 찾기 (docs/api.md 14장, v0.9): 하단 카메라 화면에서 바닥에 놓인 사진(안쪽 13×19cm + 검은 테두리 2cm
= 바깥 17×23cm)을 찾아 드론 기준 위치·방향·높이를 재고, 촬영 요청이 오면 안쪽 사진을 똑바로 펴서 잘라 낸다.

찾는 방법 (한 장마다)
1. 어두운 픽셀 이진화 두 가지: 고정 밝기(≤ max_border_gray)와 주변 평균보다 어두운 곳(적응형) → 윤곽선(구멍 포함)
   (v0.11) [inspect] clahe면 국소 대비 보정(CLAHE)한 화면에서도 같은 두 가지로 후보를 더 찾는다 (밝기 검사는 원본으로)
2. 윤곽선을 사각형 4꼭짓점으로 근사 → 변마다 직선 맞춤으로 꼭짓점을 다듬음.
   바깥 윤곽 = 바깥 17×23 (화면 가장자리에 닿은 것은 버림), 구멍 윤곽 = 안쪽 13×19 (사진 안 어두운 부분이 테두리에 붙으면 안 됨)
   → 두 가지를 모두 후보로 써서 한쪽이 망가져도 찾는다. 안쪽만 보여도(바깥이 화면에 잘림) 위치는 잰다(full_view = false).
3. 검사: ① 모양 — 가로세로 비율(23/17)이 ±size_tol/2 안, 네 각이 직각 ±MAX_ANGLE_ERR_DEG (AprilTag 1:1, 건물 윤곽 제외)
   ② 크기 — 높이 기준(TT 거리 센서 또는 그 장에서 측정한 드론 높이)이 있으면 크기를 아는 사각형으로 계산한 높이와 ±size_tol
   ③ 밝기 (v0.11, 명세 16.4) — 테두리 띠 중앙값 ≤ max(max_border_gray, 바깥 띠 × border_ratio_max),
      바깥 띠 − 테두리 띠 ≥ min(min_contrast, 바깥 띠 × min_contrast_ratio), 안쪽이 전부 검지는 않음.
      비율이 0이면 예전 절대값 기준. 자동 노출·반사로 검정이 회색(120)으로 찍혀도 바깥(220)과 비교해 통과한다.
4. 자세: 크기를 아는 사각형의 solvePnP(IPPE) → 카메라~사진 면 높이, 화면 평면 (오른쪽, 위쪽) 위치, 긴 변 방향.

좌표·방향 약속 (bridge/ugv.py와 같음)
- 화면 평면 (오른쪽, 위쪽) 성분: right = tvec.x, up = -tvec.y. 드론 앞쪽 = 화면 위쪽 + mount_yaw_deg (시계 +)
- 사진 좌표 (m): x = 짧은 변 방향, y = 긴 변 방향, z = 카메라 쪽. 위에서 보면 x 오른쪽·y 위쪽 (거울상 아님).
  사진의 +y 끝이 '위'인지 '아래'인지는 테두리만으로 알 수 없다 → 자르기 때 규칙으로 정한다 (rectify).
- rel_yaw_deg = 드론 앞쪽에서 사진 긴 변(축)까지 시계 + 각도, (-90, 90] (축이라 180° 차이는 같은 것).
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .config import InspectConfig
from .ugv import image_to_body, image_to_map, wrap180

log = logging.getLogger("bridge.border")

MAX_ANGLE_ERR_DEG = 15.0   # 사각형 네 각이 직각에서 벗어나도 되는 정도 (카메라 기울기 몇 도 + 꼭짓점 오차)
MAX_TILT_DEG = 25.0        # 사진 면이 카메라 광축에 수직에서 벗어나도 되는 정도 (드론 기울기 몇 도면 충분)
MIN_AREA_PX = 300.0        # 이보다 작은 윤곽은 보지 않음 (바깥 17×23이 약 2m 높이에서 이 정도)
MIN_HEIGHT_M, MAX_HEIGHT_M = 0.05, 3.0
SAME_PHOTO_M = 0.05        # 후보 중심이 이 거리 안이면 같은 사진
SUPPORT_TOL_PX = 1.5       # 윤곽 점이 다듬은 사각형 테두리에서 이 거리 안이면 '사각형을 지지'
MIN_SUPPORT = 0.5          # 지지율 하한 (테두리에 물체가 붙거나 사진 속 어두운 그림이 파고들면 낮아짐)
MIN_LIGHT_INNER_FRAC = 0.15  # 안쪽(사진) 중 테두리보다 min_contrast 넘게 밝은 픽셀 비율 하한 (통째로 검은 사각형 제외)
CLAHE_TILE = 4   # (v0.11) CLAHE 격자 (320x240 화면에서 격자 하나 80x60px — 사진 한 장 크기 정도). 세기는 [inspect] clahe_clip
# 탈락 단계 (뒤일수록 사진에 가까움). 모양·크기를 통과하고 밝기에서 떨어진 후보 = '그럴듯한 크기' → [사진 후보] 로그
STAGE_SHAPE, STAGE_SIZE, STAGE_BRIGHT = 0, 1, 2


def brightness_limits(cfg: InspectConfig, outside_gray: float) -> tuple[float, float]:
    """(테두리 밝기 상한, 최소 대비) — 명세 16.4. 비율이 0이면 절대값 그대로."""
    gray_max = max(cfg.max_border_gray, outside_gray * cfg.border_ratio_max)
    contrast = cfg.min_contrast if cfg.min_contrast_ratio <= 0 else min(cfg.min_contrast, outside_gray * cfg.min_contrast_ratio)
    return gray_max, contrast


def wrap90(deg: float) -> float:
    """축 방향 각도 → (-90, 90]."""
    d = (deg + 90.0) % 180.0 - 90.0
    return 90.0 if d == -90.0 else d


@dataclass
class BorderResult:
    seen: bool
    t: float                                   # 화면 시각 (time.monotonic 기준)
    status: str = ""                           # 못 찾았을 때 이유 (가장 그럴듯한 후보의 탈락 이유)
    plausible: bool = False                    # 못 찾았을 때: 모양·크기는 맞는데 밝기 검사에서 떨어진 후보가 있었는지
    n_candidates: int = 0                      # 이 장의 사각형 후보 수 (이진화 여러 가지 × 바깥·안쪽, 중복 포함)
    corners: np.ndarray | None = None          # (4,2) 바깥 테두리 꼭짓점 px (위치 계산 화면 기준, 회전 전). 사진 좌표 TL,TR,BR,BL 순
    inner_corners: np.ndarray | None = None    # (4,2) 안쪽 사진 꼭짓점 px
    H: np.ndarray | None = None                # 사진 좌표(m, 중심 원점) → 화면 px 호모그래피
    source: str = ""                           # "outer" / "inner" (어느 윤곽으로 찾았는지)
    forward_m: float | None = None             # 사진 중심의 드론 기준 위치: 앞 +
    right_m: float | None = None               #                            오른쪽 +
    height_m: float | None = None              # 카메라 ~ 사진 면 높이
    rel_yaw_deg: float | None = None           # 드론 앞쪽 → 긴 변 (시계 +, -90~90]
    axis_body_deg: float | None = None         # 드론 앞쪽 → 사진 +y 끝 (시계 +, -180~180) — 자르기 위쪽 규칙용
    axis_map_deg: float | None = None          # 사진 +y 끝의 지도 방향 (드론 지도 방향을 알 때만)
    full_view: bool = False                    # 바깥 꼭짓점 네 개가 모두 화면 안 (edge_margin_px)
    x_m: float | None = None                   # 사진 중심 지도 위치 (그 장에서 드론 위치를 측정했을 때만)
    y_m: float | None = None
    short_px: float = 0.0                      # 화면 속 바깥 짧은 변 (px)
    border_gray: float = 0.0                   # 테두리 띠 밝기 중앙값 (못 찾았으면 이유가 된 후보의 값, 못 쟀으면 0)
    outside_gray: float = 0.0                  # 바깥 띠 밝기 중앙값
    ref_height_m: float | None = None          # 크기 검사에 쓴 높이 기준
    tilt_deg: float = 0.0
    stats: dict = field(default_factory=dict)

    def payload(self, ts: float, mode: str) -> dict:
        """POST /vision/photo_rel 본문 (명세 14.2)."""
        p = {"forward_m": round(self.forward_m, 4), "right_m": round(self.right_m, 4),
             "height_m": round(self.height_m, 4), "rel_yaw_deg": round(self.rel_yaw_deg, 1),
             "full_view": bool(self.full_view), "ts": round(ts, 3), "mode": mode}
        if self.x_m is not None and self.y_m is not None:
            p["x_m"], p["y_m"] = round(self.x_m, 4), round(self.y_m, 4)
        return p

    def line(self) -> str:
        if not self.seen:
            return f"사진 없음 ({self.status})" if self.status else "사진 없음"
        s = (f"사진 앞 {self.forward_m * 100:+.1f}cm 오른쪽 {self.right_m * 100:+.1f}cm 높이 {self.height_m * 100:.0f}cm, "
             f"긴 변 {self.rel_yaw_deg:+.0f}° ({'전체' if self.full_view else '일부'} 보임, 짧은 변 {self.short_px:.0f}px, "
             f"{'바깥' if self.source == 'outer' else '안쪽'} 윤곽, 밝기 테두리 {self.border_gray:.0f}/바깥 {self.outside_gray:.0f})")
        if self.x_m is not None:
            s += f" | 지도 ({self.x_m:.3f}, {self.y_m:.3f}) m"
        return s


# ---------------------------------------------------------------- 사각형 다듬기

def _signed_area(q: np.ndarray) -> float:
    x, y = q[:, 0], q[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def _line_intersect(l1, l2):
    (vx1, vy1, x1, y1), (vx2, vy2, x2, y2) = l1, l2
    den = vx1 * vy2 - vy1 * vx2
    if abs(den) < 1e-9:
        return None
    s = ((x2 - x1) * vy2 - (y2 - y1) * vx2) / den
    return np.array([x1 + s * vx1, y1 + s * vy1])


def _dist_to_quad(pts: np.ndarray, q: np.ndarray) -> np.ndarray:
    """점들에서 사각형 테두리(네 선분)까지 가장 가까운 거리 (px)."""
    best = np.full(len(pts), np.inf)
    for k in range(4):
        a, b = q[k], q[(k + 1) % 4]
        d = b - a
        L2 = float(d @ d)
        t = np.clip((pts - a) @ d / L2, 0.0, 1.0) if L2 > 0 else np.zeros(len(pts))
        best = np.minimum(best, np.linalg.norm(pts - (a + t[:, None] * d), axis=1))
    return best


def refine_quad(contour: np.ndarray, approx: np.ndarray, outward_px: float):
    """근사 사각형 네 변 근처(변 가운데 76%, 변에서 tol px 안)의 윤곽 점에만 직선을 맞춰 교점으로 꼭짓점을 다듬는다.
    → 테두리에 붙은 작은 돌기(바깥 물체)나 안쪽으로 파고든 어두운 그림이 꼭짓점을 끌고 가지 않는다.
    findContours 점은 어두운 픽셀 중심이라 실제 경계에서 0.5px 어두운 쪽 → outward_px만큼 밀어 경계로 옮긴다
    (바깥 윤곽: 바깥쪽 +0.5, 구멍 윤곽: 사진 쪽(안쪽) = -0.5).
    반환: (꼭짓점 (4,2), 지지율 = 다듬은 사각형에서 SUPPORT_TOL_PX 안에 있는 윤곽 점 비율) 또는 None."""
    pts = contour.reshape(-1, 2).astype(np.float64)
    ap = approx.reshape(-1, 2).astype(np.float64)
    center = ap.mean(axis=0)
    lens = [np.linalg.norm(ap[(k + 1) % 4] - ap[k]) for k in range(4)]
    tol = max(1.5, 0.04 * min(lens))
    lines = []
    for k in range(4):
        p0, p1 = ap[k], ap[(k + 1) % 4]
        L = lens[k]
        if L < 4:
            return None
        u = (p1 - p0) / L
        nrm = np.array([-u[1], u[0]])
        rel = pts - p0
        t, e = rel @ u / L, rel @ nrm
        side = pts[(t > 0.12) & (t < 0.88) & (np.abs(e) <= tol)]
        if len(side) < max(4, 0.3 * L):
            return None
        vx, vy, x0, y0 = cv2.fitLine(side.astype(np.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        n2 = np.array([-vy, vx])
        if n2 @ (np.array([x0, y0]) - center) < 0:
            n2 = -n2
        x0, y0 = np.array([x0, y0]) + n2 * outward_px
        lines.append((vx, vy, x0, y0))
    out = []
    for k in range(4):
        p = _line_intersect(lines[k - 1], lines[k])
        if p is None:
            return None
        out.append(p)
    q = np.array(out)
    if np.max(np.linalg.norm(q - ap, axis=1)) > 4.0 + 0.08 * np.sqrt(abs(_signed_area(ap))):
        return None   # 다듬은 꼭짓점이 근사값에서 너무 멀다 (윤곽이 사각형이 아님)
    support = float(np.mean(_dist_to_quad(pts, q) <= SUPPORT_TOL_PX + abs(outward_px)))
    return q, support


def _approx_quad(c: np.ndarray):
    """윤곽 → 볼록 사각형 근사. 안 되면 볼록 껍질로 한 번 더 (테두리에 작은 물체가 붙은 경우)."""
    for poly in (c, cv2.convexHull(c)):
        approx = cv2.approxPolyDP(poly, 0.04 * cv2.arcLength(poly, True), True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            return approx
    return None


_clahe = None
_clahe_clip = None


def equalize(gray: np.ndarray, clip: float = 3.0) -> np.ndarray:
    """국소 대비 보정 (CLAHE) — 자동 노출로 회색이 된 검정·밝게 뜬 화면에서 테두리를 도드라지게."""
    global _clahe, _clahe_clip
    if _clahe is None or _clahe_clip != clip:
        _clahe, _clahe_clip = cv2.createCLAHE(clipLimit=clip, tileGridSize=(CLAHE_TILE, CLAHE_TILE)), clip
    return _clahe.apply(gray)


def quad_candidates(gray: np.ndarray, cfg: InspectConfig):
    """어두운 영역의 바깥 윤곽·구멍 윤곽 중 사각형 → [(꼭짓점 (4,2), "outer"/"inner", 윤곽 넓이, 지지율)].
    clahe면 CLAHE 화면에서도 같은 이진화로 찾는다 (같은 사진이 여러 번 나와도 measure가 하나로 묶는다)."""
    h, w = gray.shape
    block = max(15, int(round(min(w, h) / 6)) | 1)
    binaries = []
    for g in ([gray, equalize(gray, cfg.clahe_clip)] if cfg.clahe else [gray]):
        binaries.append((g <= cfg.max_border_gray).astype(np.uint8) * 255)
        binaries.append(cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV,
                                              block, max(5.0, cfg.min_contrast / 2)))
    out = []
    for b in binaries:
        contours, hier = cv2.findContours(b, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        if hier is None:
            continue
        for c, hh in zip(contours, hier[0]):
            area = cv2.contourArea(c)
            if area < MIN_AREA_PX:
                continue
            is_hole = hh[3] != -1
            x, y, cw, ch = cv2.boundingRect(c)
            if x <= 1 or y <= 1 or x + cw >= w - 1 or y + ch >= h - 1:
                continue   # 화면 가장자리에 잘린 윤곽은 꼭짓점이 틀린다
            approx = _approx_quad(c)
            if approx is None:
                continue
            r = refine_quad(c, approx, -0.5 if is_hole else 0.5)
            if r is None or r[1] < MIN_SUPPORT:
                continue
            out.append((r[0], "inner" if is_hole else "outer", area, r[1]))
    return out


# ---------------------------------------------------------------- 찾기

class BorderDetector:
    def __init__(self, cfg: InspectConfig):
        self.cfg = cfg
        A, B = cfg.outer_short_m / 2, cfg.outer_long_m / 2
        a, b = cfg.inner_short_m / 2, cfg.inner_long_m / 2
        self.half = {"outer": (A, B), "inner": (a, b)}

    @staticmethod
    def _rect(a: float, b: float) -> np.ndarray:
        """사진 좌표 사각형 (TL, TR, BR, BL) — 위에서 볼 때 x 오른쪽, y 위쪽. 0→1이 짧은 변."""
        return np.array([[-a, b], [a, b], [a, -b], [-a, -b]], np.float64)

    def _band_masks(self, H: np.ndarray, shape):
        """테두리 띠(가운데 절반)·바깥 띠(0.5~2cm 바깥)·안쪽 사진 영역 마스크."""
        A, B = self.half["outer"]
        a, b = self.half["inner"]
        bw = self.cfg.border_cm / 100

        def poly(ha, hb):
            p = cv2.perspectiveTransform(self._rect(ha, hb).reshape(-1, 1, 2), H).reshape(-1, 2)
            return np.round(p * 16).astype(np.int32)

        def ring(o, i):
            m = np.zeros(shape, np.uint8)
            cv2.fillPoly(m, [poly(*o)], 255, cv2.LINE_8, 4)
            if i is not None:
                cv2.fillPoly(m, [poly(*i)], 0, cv2.LINE_8, 4)
            return m > 0

        q = 0.25 * bw
        border = ring((A - q, B - q), (a + q, b + q))
        outside = ring((A + bw, B + bw), (A + q, B + q))
        inner = ring((a - q, b - q), None)
        return border, outside, inner

    def _check(self, gray, q_px, kind, K, dist, mount_yaw_deg, ref_h, ref_tol):
        """후보 하나 검사 → (BorderResult 또는 None, 탈락 이유, 정보 {"stage", "border_gray", "outside_gray", "short_px"}).
        stage: 떨어진 단계 (STAGE_SHAPE 모양·자세 / STAGE_SIZE 크기 / STAGE_BRIGHT 밝기·대비·안쪽)."""
        info = {"stage": STAGE_SHAPE}
        res, why = self._check_inner(gray, q_px, kind, K, dist, mount_yaw_deg, ref_h, ref_tol, info)
        return res, why, info

    def _check_inner(self, gray, q_px, kind, K, dist, mount_yaw_deg, ref_h, ref_tol, info):
        cfg = self.cfg
        h, w = gray.shape
        q = np.asarray(q_px, np.float64)
        if _signed_area(q) < 0:     # 화면 좌표(y 아래)에서 넓이 + = 위에서 본 사진 좌표 TL,TR,BR,BL 순서
            q = q[::-1].copy()
        nq = cv2.undistortPoints(q.reshape(-1, 1, 2), K, dist).reshape(-1, 2)
        sides = [np.linalg.norm(nq[(k + 1) % 4] - nq[k]) for k in range(4)]
        if sides[0] + sides[2] > sides[1] + sides[3]:   # 0→1이 짧은 변이 되게
            q, nq = np.roll(q, -1, axis=0), np.roll(nq, -1, axis=0)
            sides = sides[1:] + sides[:1]
        short, long_ = (sides[0] + sides[2]) / 2, (sides[1] + sides[3]) / 2
        if short <= 0:
            return None, "모양 이상"
        ha, hb = self.half[kind]
        want = hb / ha
        aspect = long_ / short
        aspect_tol = cfg.size_tol / 2
        if abs(aspect / want - 1) > aspect_tol:
            return None, f"가로세로 비율 {aspect:.2f} (기대 {want:.2f})"
        for k in range(4):
            v1, v2 = nq[k - 1] - nq[k], nq[(k + 1) % 4] - nq[k]
            ang = math.degrees(math.acos(float(np.clip(v1 @ v2 / (np.linalg.norm(v1) * np.linalg.norm(v2)), -1, 1))))
            if abs(ang - 90) > MAX_ANGLE_ERR_DEG:
                return None, f"각 {ang:.0f}°"
        obj2 = self._rect(ha, hb)
        obj3 = np.c_[obj2, np.zeros(4)]
        try:
            ok, rvecs, tvecs, _ = cv2.solvePnPGeneric(obj3, q.reshape(-1, 1, 2), K, dist, flags=cv2.SOLVEPNP_IPPE)
        except cv2.error:
            ok = False
        if not ok or not rvecs:
            return None, "자세 계산 실패"
        best = None
        for rv, tv in zip(rvecs, tvecs):
            R = cv2.Rodrigues(rv)[0]
            tv = tv.ravel()
            if tv[2] <= 0:
                continue
            tilt = math.degrees(math.acos(float(np.clip(-R[2, 2], -1.0, 1.0))))   # 사진 z(카메라 쪽) vs 광축 반대
            if best is None or tilt < best[2]:
                best = (R, tv, tilt)
        if best is None:
            return None, "사진이 카메라 뒤"
        R, tv, tilt = best
        if tilt > MAX_TILT_DEG:
            return None, f"기울기 {tilt:.0f}°"
        height = abs(float(R[:, 2] @ tv))    # 카메라 → 사진 면 수직 거리
        info["stage"] = STAGE_SIZE
        if not MIN_HEIGHT_M <= height <= MAX_HEIGHT_M:
            return None, f"높이 {height * 100:.0f}cm (범위 밖)"
        if ref_h is not None and ref_h > 0:
            ratio = ref_h / height          # 실제 크기 / 17×23 가정 크기
            if abs(ratio - 1) > ref_tol:
                return None, f"크기 {ratio * 100:.0f}% (높이 기준 {ref_h * 100:.0f}cm, 계산 {height * 100:.0f}cm)"
        # 사진 좌표(m) → 화면 px (렌즈 왜곡은 꼭짓점 네 개로만 반영 — TT 추정 카메라는 왜곡 0)
        H = cv2.getPerspectiveTransform(obj2.astype(np.float32), q.astype(np.float32))
        A, B = self.half["outer"]
        a, b = self.half["inner"]
        outer = cv2.perspectiveTransform(self._rect(A, B).reshape(-1, 1, 2), H).reshape(-1, 2) if kind == "inner" else q
        inner = cv2.perspectiveTransform(self._rect(a, b).reshape(-1, 1, 2), H).reshape(-1, 2) if kind == "outer" else q
        H_outer = cv2.getPerspectiveTransform(self._rect(A, B).astype(np.float32), outer.astype(np.float32))
        border_m, outside_m, inner_m = self._band_masks(H_outer, gray.shape)
        nb, no = int(border_m.sum()), int(outside_m.sum())
        info["stage"] = STAGE_BRIGHT
        info["short_px"] = float(np.mean([np.linalg.norm(outer[1] - outer[0]), np.linalg.norm(outer[3] - outer[2])]))
        if nb < 20:
            return None, "테두리 띠가 너무 얇음"
        bg = float(np.median(gray[border_m]))
        info["border_gray"] = bg
        og = float(np.median(gray[outside_m])) if no >= 20 else None
        if og is None:
            if bg > cfg.max_border_gray:   # 바깥을 모르면 절대값 기준
                return None, f"테두리 밝기 {bg:.0f} > {cfg.max_border_gray:.0f} (바깥 띠가 화면 밖)"
            return None, "바깥 띠가 화면 밖"
        info["outside_gray"] = og
        gray_max, need = brightness_limits(cfg, og)
        if bg > gray_max:
            return None, f"테두리 밝기 {bg:.0f} > {gray_max:.0f}"
        if og - bg < need:
            return None, f"대비 {og - bg:.0f} < {need:.0f}"
        if inner_m.any():
            light = float(np.mean(gray[inner_m] > bg + need))
            if light < MIN_LIGHT_INNER_FRAC:
                return None, "안쪽도 검음 (사진 아님)"
        m = cfg.edge_margin_px
        full = bool(np.all((outer[:, 0] >= m) & (outer[:, 0] <= w - 1 - m) & (outer[:, 1] >= m) & (outer[:, 1] <= h - 1 - m)))
        right, up = float(tv[0]), float(-tv[1])
        fwd, rgt = image_to_body(right, up, mount_yaw_deg)
        axis_img = math.degrees(math.atan2(R[0, 1], -R[1, 1]))   # 사진 +y가 화면 위쪽에서 시계로 돈 각도
        axis_body = wrap180(axis_img - mount_yaw_deg)
        short_px = float(np.mean([np.linalg.norm(outer[1] - outer[0]), np.linalg.norm(outer[3] - outer[2])]))
        res = BorderResult(True, 0.0, "찾음", corners=outer, inner_corners=inner, H=H, source=kind,
                           forward_m=fwd, right_m=rgt, height_m=height, rel_yaw_deg=wrap90(axis_body),
                           axis_body_deg=axis_body, full_view=full, short_px=short_px, border_gray=bg, outside_gray=og,
                           ref_height_m=ref_h, tilt_deg=tilt)
        res.stats = {"right_img_m": right, "up_img_m": up, "axis_img_deg": axis_img}
        return res, ""

    def measure(self, image: np.ndarray, t: float, K: np.ndarray, dist: np.ndarray, mount_yaw_deg: float,
                drone=None, ref_height_m: float | None = None, ref_tol: float | None = None) -> BorderResult:
        """image: 위치 계산 화면 (흑백 또는 컬러). drone: 위치 계산 결과(PoseResult) — 그 장에서 측정했으면 지도 위치·방향까지.
        ref_height_m: 카메라~바닥 높이 기준(거리 센서 등). 있으면 크기 검사(±ref_tol, 기본 size_tol), 없으면 모양·밝기만으로 판단.
        (높이 기준이 없으면 비율이 비슷한 더 작은 검은 테두리 인쇄물을 구별할 수 없다 — 합성 지도의 옛 슬롯 사진이 그랬다.)"""
        tol = self.cfg.size_tol if ref_tol is None else ref_tol
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        found, best = [], None   # best = 못 찾았을 때 이유로 쓸 후보: (그럴듯한가, 넓이, 이유, 정보)
        cands = quad_candidates(gray, self.cfg)
        for q, kind, area, support in cands:
            r, why, info = self._check(gray, q, kind, K, dist, mount_yaw_deg, ref_height_m, tol)
            if r is not None:
                r.stats["support"] = support
                found.append(r)
                continue
            key = (info["stage"] >= STAGE_BRIGHT, area)
            if best is None or key > best[:2]:
                best = (*key, why, info)
        if not found:
            # 이유: 모양·크기가 맞는(밝기에서 떨어진) 후보 중 가장 큰 것, 없으면 가장 큰 후보 (실물 조정용, 명세 16.4)
            res = BorderResult(False, t, best[2] if best else "", n_candidates=len(cands))
            if best is not None:
                res.plausible = best[0]
                res.border_gray = best[3].get("border_gray", 0.0)
                res.outside_gray = best[3].get("outside_gray", 0.0)
                res.short_px = best[3].get("short_px", 0.0)
            return res
        # 같은 사진이 여러 번(이진화 두 가지 × 바깥·안쪽) 나온다 → 사진마다(중심 5cm 안) 지지율이 가장 높은 것
        # (같으면 바깥 윤곽), 사진이 여럿이면 드론 바로 아래에 가까운 것
        found.sort(key=lambda r: (-round(r.stats["support"], 2), r.source != "outer"))
        reps = []
        for r in found:
            if all(math.hypot(r.forward_m - p.forward_m, r.right_m - p.right_m) > SAME_PHOTO_M for p in reps):
                reps.append(r)
        res = min(reps, key=lambda r: math.hypot(r.forward_m, r.right_m))
        res.t = t
        res.n_candidates = len(cands)
        if (drone is not None and getattr(drone, "ok", False) and getattr(drone, "measured", False)
                and drone.x_m is not None and drone.yaw_deg is not None):
            dx, dy = image_to_map(res.stats["right_img_m"], res.stats["up_img_m"], drone.yaw_deg)
            res.x_m, res.y_m = drone.x_m + dx, drone.y_m + dy
            res.axis_map_deg = (drone.yaw_deg + res.stats["axis_img_deg"]) % 360
        return res


# ---------------------------------------------------------------- 자르기

def plus_y_is_up(res: BorderResult, up_map_deg: float | None = None) -> bool:
    """자른 사진의 위쪽 규칙 (명세 14.3): 그 장에서 드론 지도 방향을 알면 지도 위쪽(+y)에 가까운 끝,
    모르면 드론 앞쪽에 가까운 끝.
    (v0.11) up_map_deg: mode 4처럼 사진 위쪽의 지도 방향을 알 때(태그에서 먼 쪽, expected.axis_deg) — 드론 지도 방향을
    알면 그 방향에 가까운 끝이 위 (태그 기준으로 자른 사진과 같은 방향)."""
    if res.axis_map_deg is not None:
        ref = 0.0 if up_map_deg is None else up_map_deg
        return math.cos(math.radians(res.axis_map_deg - ref)) >= 0
    return math.cos(math.radians(res.axis_body_deg or 0.0)) >= 0


def rectify(image: np.ndarray, res: BorderResult, cfg: InspectConfig, width_px: int,
            up_map_deg: float | None = None) -> np.ndarray:
    """안쪽 13×19cm(crop_include_border면 바깥 17×23)를 세로로 긴 사진(폭 width_px)으로 편다.
    위쪽 = plus_y_is_up(res, up_map_deg)."""
    if cfg.crop_include_border:
        a, b = cfg.outer_short_m / 2, cfg.outer_long_m / 2
    else:
        a, b = cfg.inner_short_m / 2, cfg.inner_long_m / 2
    W = int(width_px)
    Hh = max(2, int(round(W * b / a)))
    s = 1.0 if plus_y_is_up(res, up_map_deg) else -1.0     # 아래쪽이 +y면 180° 돌림 (x도 같이 뒤집어 거울상이 되지 않게)
    # 출력 px (u, v) → 사진 좌표 (m): x = s·(-a + (u+0.5)·2a/W), y = s·(b - (v+0.5)·2b/Hh)
    A = np.array([[s * 2 * a / W, 0, s * (-a + a / W)],
                  [0, -s * 2 * b / Hh, s * (b - b / Hh)],
                  [0, 0, 1]], np.float64)
    M = res.H @ A
    return cv2.warpPerspective(image, M, (W, Hh), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_REPLICATE)


# ---------------------------------------------------------------- 앱 영상 표시

def draw_overlay(img: np.ndarray, res: BorderResult) -> np.ndarray:
    """앱으로 보낼 화면(회전 전)에 테두리(초록 = 전체 보임, 노랑 = 일부)와 사진 위쪽 표시를 그린다 (컬러로 바꿔서)."""
    out = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img.copy()
    if not res.seen or res.corners is None:
        return out
    color = (0, 220, 0) if res.full_view else (0, 220, 255)
    cv2.polylines(out, [np.round(res.corners).astype(np.int32)], True, color, 2, cv2.LINE_AA)
    if res.inner_corners is not None:
        cv2.polylines(out, [np.round(res.inner_corners).astype(np.int32)], True, color, 1, cv2.LINE_AA)
    c = res.corners
    top = (c[0] + c[1]) / 2 if plus_y_is_up(res) else (c[2] + c[3]) / 2    # 자를 때 위쪽이 될 변
    center = c.mean(axis=0)
    cv2.arrowedLine(out, tuple(np.round(center).astype(int)), tuple(np.round(top).astype(int)),
                    (255, 160, 0), 2, cv2.LINE_AA, tipLength=0.25)
    return out


def overlay_text(img: np.ndarray, res: BorderResult | None, row: int = 0) -> np.ndarray:
    """회전·축소한 뒤의 앱 화면 왼쪽 위 row번째 줄 (영문). 못 봤으면 "PHOTO --"."""
    out = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img.copy()
    if res is not None and res.seen:
        txt = (f"PHOTO F{res.forward_m * 100:+.0f} R{res.right_m * 100:+.0f} H{res.height_m * 100:.0f}cm "
               f"{res.rel_yaw_deg:+.0f}deg{'' if res.full_view else ' (part)'}")
        color = (0, 220, 0) if res.full_view else (0, 220, 255)
    else:
        txt, color = "PHOTO --", (0, 0, 255)
    font, scale = cv2.FONT_HERSHEY_SIMPLEX, 0.45
    (tw, th), base = cv2.getTextSize(txt, font, scale, 1)
    y0 = 2 + row * (th + base + 8)
    cv2.rectangle(out, (2, y0), (8 + tw, y0 + 6 + th + base), (0, 0, 0), -1)
    cv2.putText(out, txt, (5, y0 + 3 + th), font, scale, color, 1, cv2.LINE_AA)
    return out
