"""Synthetic slider challenges + gap_solver tests."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from tcaptcha_solver.gap_solver import (
    GapResult,
    measure_border,
    piece_visual_left,
    solve_gap,
)
from tcaptcha_solver.human_drag import map_piece_offset_to_slider


def _encode(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def make_challenge(
    width: int = 300,
    height: int = 150,
    gap_x: int = 140,
    gap_y: int = 40,
    piece_w: int = 46,
    piece_h: int = 46,
    seed: int = 7,
) -> tuple[bytes, bytes, int]:
    """Return (background_png, piece_png, expected_gap_x).

    Realistic model: the piece is cut FROM the gap location; the gap keeps the
    original texture but darkened (shadow), like Tencent/Aliyun sliders.
    """
    rng = np.random.default_rng(seed)
    bg = rng.integers(40, 200, size=(height, width, 3), dtype=np.uint8)
    bg = cv2.GaussianBlur(bg, (7, 7), 0)
    # add a strong structure so template match is distinctive
    cv2.rectangle(bg, (60, 20), (200, 120), (220, 180, 90), 3)
    cv2.putText(bg, "R66", (90, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (30, 30, 30), 3)
    bg = cv2.GaussianBlur(bg, (3, 3), 0)

    # piece = original content at the gap, with alpha
    piece_bgr = bg[gap_y : gap_y + piece_h, gap_x : gap_x + piece_w].copy()
    alpha = np.zeros((piece_h, piece_w), dtype=np.uint8)
    alpha[3:-3, 3:-3] = 255
    # soft shadow ring on alpha (typical jigsaw edge)
    piece = np.dstack([piece_bgr, alpha])

    # hole = same texture, darkened (shadow), plus a slightly darker core
    hole = bg[gap_y : gap_y + piece_h, gap_x : gap_x + piece_w].copy()
    hole = (hole.astype(np.float32) * 0.35).astype(np.uint8)
    # darken border more (drop shadow)
    hole[0:3, :] = (hole[0:3, :].astype(np.float32) * 0.5).astype(np.uint8)
    hole[:, 0:3] = (hole[:, 0:3].astype(np.float32) * 0.5).astype(np.uint8)
    bg[gap_y : gap_y + piece_h, gap_x : gap_x + piece_w] = hole

    return _encode(bg), _encode(piece), gap_x


def test_detects_piece_on_textured_background():
    bg, piece, expected = make_challenge(gap_x=140)
    result = solve_gap(bg, piece, min_confidence=0.4)
    assert result.ok, f"confidence too low: {result}"
    assert abs(result.x - expected) <= 3, f"x={result.x} expected≈{expected}"


def test_detects_dark_cutout_without_piece():
    bg, _piece, expected = make_challenge(gap_x=90, piece_w=50, piece_h=50)
    result = solve_gap(bg, None, min_confidence=0.3)
    assert abs(result.x - expected) <= 6, f"x={result.x} expected≈{expected} ({result})"


def test_near_left_edge():
    bg, piece, expected = make_challenge(gap_x=8, gap_y=30)
    result = solve_gap(bg, piece, min_confidence=0.3)
    assert abs(result.x - expected) <= 4


def test_near_right_edge():
    bg, piece, expected = make_challenge(gap_x=240, gap_y=60, width=300)
    result = solve_gap(bg, piece, min_confidence=0.3)
    assert abs(result.x - expected) <= 4


def test_map_piece_offset_respects_track_limit():
    # sprite 300px wide, gap at 150 → 50% of track
    d = map_piece_offset_to_slider(150, 300, track_limit=246.0)
    assert 120 <= d <= 130
    # clamp beyond sprite
    d2 = map_piece_offset_to_slider(400, 300, track_limit=246.0)
    assert d2 == 246.0
    d3 = map_piece_offset_to_slider(-10, 300, track_limit=246.0)
    assert d3 == 0.0


def test_invalid_image_raises():
    with pytest.raises(ValueError):
        solve_gap(b"not-an-image", None)


@pytest.mark.parametrize("gap_x", [5, 75, 160, 250])
def test_various_positions(gap_x: int):
    bg, piece, expected = make_challenge(gap_x=gap_x, width=300)
    result = solve_gap(bg, piece, min_confidence=0.35)
    assert abs(result.x - expected) <= 3, f"got {result.x} want {expected}"


def test_measure_border():
    img = np.full((80, 120), 100, np.uint8)
    img[30:50, 40:60] = 200  # bright outline box
    img[33:47, 43:57] = 30  # dark core
    core = GapResult(43, 33, 1.0, "cutout", 120, 80, 14, 14)
    assert measure_border(_encode(img), core) == 3


def test_measure_border_absent():
    img = np.full((80, 120), 100, np.uint8)
    img[33:47, 43:57] = 30
    core = GapResult(43, 33, 1.0, "cutout", 120, 80, 14, 14)
    assert measure_border(_encode(img), core) == 0


def test_piece_visual_left():
    clean = np.full((40, 60), 120, np.uint8)
    with_piece = clean.copy()
    with_piece[8:18, 10:22] = 250
    left = piece_visual_left(
        _encode(with_piece), _encode(clean), 10.0, 8.0, 12.0, 10.0, 60.0
    )
    assert left == pytest.approx(10.0, abs=0.5)


def test_piece_visual_left_unchanged():
    a = np.full((40, 60), 120, np.uint8)
    left = piece_visual_left(_encode(a), _encode(a.copy()), 10.0, 8.0, 12.0, 10.0, 60.0)
    assert left is None


def test_notch_brighter_than_default_threshold():
    """Notch darker than the photo but above mean*0.55 -> needs the 0.68 fallback."""
    rng = np.random.default_rng(11)
    bg = np.full((150, 300, 3), 200, np.int16)
    bg += rng.integers(-6, 7, bg.shape, dtype=np.int16)
    bg = np.clip(bg, 0, 255).astype(np.uint8)
    bg[45:95, 200:250] = 130  # notch: darker than bg(200) but above 0.55*200=110
    result = solve_gap(_encode(bg), None, min_confidence=0.55)
    assert result.ok, f"{result}"
    assert abs(result.x - 200) <= 6, f"x={result.x} expected≈200 ({result})"
