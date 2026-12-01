"""Locate the puzzle gap in a Tencent TCaptcha slider challenge.

Works on two common layouts:
  * separate background + puzzle-piece sprite (sprite has alpha)
  * single background with a visible dark cut-out (gap only)

Returns the horizontal offset in image pixels with sub-pixel refinement.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class GapResult:
    x: int
    y: int
    confidence: float
    method: str
    img_w: int = 0
    img_h: int = 0
    w: int = 0
    h: int = 0

    @property
    def ok(self) -> bool:
        return self.confidence > 0


def _decode(data: bytes) -> np.ndarray:
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("could not decode image bytes")
    return img


def _to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img
    if img.shape[2] == 4:
        # composite alpha over mid-gray so transparent pixels do not dominate
        bgr = img[:, :, :3].astype(np.float32)
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        gray_in = bgr * alpha + 128.0 * (1.0 - alpha)
        return cv2.cvtColor(gray_in.astype(np.uint8), cv2.COLOR_BGR2GRAY)
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def _alpha_mask(piece: np.ndarray) -> np.ndarray | None:
    if piece.ndim == 3 and piece.shape[2] == 4:
        mask = piece[:, :, 3]
        if mask.max() > 0 and (mask < 250).any():
            return (mask > 127).astype(np.uint8)
    return None


def _subpixel_refine(bg: np.ndarray, x: int, y: int, w: int, h: int) -> tuple[int, float]:
    """Parabola fit around the best integer match for ~0.5px accuracy."""
    if not (0 < x < bg.shape[1] - w - 1):
        return int(x), 0.0
    patch = bg[y : y + h, x : x + w].astype(np.float32)
    best = float("inf")
    best_x = x
    scores: dict[int, float] = {}
    for dx in (-2, -1, 0, 1, 2):
        xx = x + dx
        if xx < 0 or xx + w > bg.shape[1]:
            continue
        cand = bg[y : y + h, xx : xx + w].astype(np.float32)
        s = float(np.mean((cand - patch) ** 2))
        scores[xx] = s
        if s < best:
            best = s
            best_x = xx
    left = scores.get(best_x - 1)
    mid = scores.get(best_x)
    right = scores.get(best_x + 1)
    if left is not None and mid is not None and right is not None:
        denom = left - 2 * mid + right
        if abs(denom) > 1e-6:
            delta = 0.5 * (left - right) / denom
            if -1 <= delta <= 1:
                return int(round(best_x + float(delta))), 1.0
    return int(best_x), 0.0


def _match_template(bg_gray: np.ndarray, piece: np.ndarray, mask: np.ndarray | None) -> GapResult:
    h, w = piece.shape[:2]
    if bg_gray.shape[0] < h or bg_gray.shape[1] < w:
        return GapResult(0, 0, 0.0, "template_too_large")
    if mask is not None:
        res = cv2.matchTemplate(bg_gray, piece, cv2.TM_CCORR_NORMED, mask=mask)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
    else:
        res = cv2.matchTemplate(bg_gray, piece, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    x, y = max_loc
    sx, _ = _subpixel_refine(bg_gray, x, y, w, h)
    return GapResult(int(round(sx)), int(y), float(max_val), "template", 0, 0, w, h)


def _pick_cutout(bg_gray: np.ndarray, binary: np.ndarray) -> GapResult | None:
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best: tuple[float, int, int, int, int] | None = None
    bg_h, bg_w = bg_gray.shape[:2]
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        area = w * h
        if area < 400 or w < 15 or h < 15:
            continue
        if w > bg_w * 0.6 or h > bg_h * 0.6:
            continue
        # the notch always sits inside the image with margin; border-hugging
        # dark regions are photo shadows and must not win the score
        if x <= 1 or y <= 1 or x + w >= bg_w - 1 or y + h >= bg_h - 1:
            continue
        aspect = w / h
        if not (0.5 <= aspect <= 2.2):
            continue
        fill = cv2.contourArea(c) / area if area else 0
        if fill < 0.55:
            continue
        score = area * fill
        if best is None or score > best[0]:
            best = (score, x, y, w, h)
    if best is None:
        return None
    _, x, y, w, h = best
    # confidence from how dark the region is vs the rest
    region = bg_gray[y : y + h, x : x + w].astype(np.float32)
    rest = float(bg_gray.mean())
    darkness = max(0.0, (rest - float(region.mean())) / max(rest, 1.0))
    conf = min(0.95, 0.35 + darkness * 1.6)
    return GapResult(int(x), int(y), float(conf), "cutout", 0, 0, w, h)


def _detect_cutout(bg_gray: np.ndarray) -> GapResult:
    """Find a dark rectangular cut-out directly on the background."""
    blur = cv2.GaussianBlur(bg_gray, (5, 5), 0)
    mean = float(blur.mean())
    # 0.55 matches the usual notch; the other multipliers catch challenges
    # where the notch is brighter than the photo mean or the photo is very
    # dark (flaky no_cutout on real runs).
    for mult in (0.55, 0.42, 0.68):
        thr = int(max(30, mean * mult))
        _, binary = cv2.threshold(blur, thr, 255, cv2.THRESH_BINARY_INV)
        # Primary: no morphology. A global CLOSE can merge the notch with dark
        # photo regions (shadows, water) and the merged blob fails the filters.
        hit = _pick_cutout(bg_gray, binary)
        if hit is not None:
            return hit
        # Fallback: CLOSE heals speckles inside a fragmented notch.
        closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        hit = _pick_cutout(bg_gray, closed)
        if hit is not None:
            return hit
    return GapResult(0, 0, 0.0, "no_cutout")


def solve_gap(
    background: bytes,
    piece: bytes | None = None,
    min_confidence: float = 0.55,
) -> GapResult:
    """Return the gap position for a challenge.

    Parameters
    ----------
    background:
        Bytes of the background image.
    piece:
        Optional bytes of the puzzle-piece sprite (with alpha).
    min_confidence:
        Results below this confidence are marked as not ok.
    """
    bg = _decode(background)
    bg_gray = _to_gray(bg)
    img_w = int(bg_gray.shape[1])
    img_h = int(bg_gray.shape[0])

    result: GapResult
    if piece:
        pc = _decode(piece)
        # some challenges ship the sprite already composited; use gray cutout too
        mask = _alpha_mask(pc)
        pc_gray = _to_gray(pc)
        if mask is not None and mask.any():
            result = _match_template(bg_gray, pc_gray, mask)
        else:
            result = _match_template(bg_gray, pc_gray, None)
            if result.confidence < min_confidence:
                cut = _detect_cutout(bg_gray)
                if cut.confidence > result.confidence:
                    result = cut
    else:
        result = _detect_cutout(bg_gray)

    result = GapResult(
        result.x, result.y, result.confidence, result.method, img_w, img_h, result.w, result.h
    )
    if result.confidence < min_confidence:
        return GapResult(
            result.x,
            result.y,
            result.confidence,
            f"low:{result.method}",
            img_w,
            img_h,
            result.w,
            result.h,
        )
    return result


def solve_gap_files(background_path: str, piece_path: str | None = None) -> GapResult:
    with open(background_path, "rb") as f:
        bg = f.read()
    piece = None
    if piece_path:
        with open(piece_path, "rb") as f:
            piece = f.read()
    return solve_gap(bg, piece)


def measure_border(bg: bytes, core: GapResult) -> int:
    """Width in image px of the bright outline just left of the notch core.

    The notch is drawn with a light border; aligning the piece to the dark
    core overshoots by the border width, which is enough to fail verification.
    """
    img = _decode(bg)
    gray = _to_gray(img)
    if core.x <= 4 or core.w <= 0 or core.h <= 0 or gray.shape[0] == 0:
        return 0
    cy = min(gray.shape[0] - 1, core.y + core.h // 2)
    row = gray[cy].astype(int)
    cx = min(core.x, gray.shape[1] - 1)
    lo = max(0, cx - 16)
    if cx - 4 <= lo:
        return 0
    bg_val = float(np.median(row[lo : cx - 3]))
    hi = min(gray.shape[1], cx + 5)
    core_val = float(np.median(row[cx:hi]))
    hi_t = core_val + 50
    lo_t = bg_val + 15
    n = 0
    i = cx - 1
    while i > max(0, cx - 10) and row[i] > hi_t and row[i] > lo_t:
        n += 1
        i -= 1
    return n


def piece_visual_left(
    shot_with: bytes,
    shot_clean: bytes,
    box_x: float,
    box_y: float,
    box_w: float,
    box_h: float,
    bg_css_w: float,
) -> float | None:
    """Left edge (element CSS px) of the piece graphic inside its DOM box.

    The sprite is inset within the .tc-fg-item box, so aligning the box to
    the notch overshoots; diffing a shot with the piece against a clean shot
    recovers the graphic's true position.
    """
    a = _to_gray(_decode(shot_with))
    b = _to_gray(_decode(shot_clean))
    if a.shape != b.shape or a.size == 0:
        return None
    scale = a.shape[1] / bg_css_w if bg_css_w else 1.0
    x0 = max(0, int(box_x * scale) - 2)
    y0 = max(0, int(box_y * scale) - 2)
    x1 = min(a.shape[1], int((box_x + box_w) * scale) + 3)
    y1 = min(a.shape[0], int((box_y + box_h) * scale) + 3)
    if x1 <= x0 or y1 <= y0:
        return None
    d = cv2.absdiff(a[y0:y1, x0:x1], b[y0:y1, x0:x1])
    _, xs = np.where(d > 12)
    if xs.size == 0:
        return None
    return (x0 + int(np.min(xs))) / scale
