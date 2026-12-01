"""Human-like slider drag over CDP Input.dispatchMouseEvent.

Trajectory model (validated against slider-captcha-lab notes):
  * 1-3 random pre-moves near the handle
  * press with +/-2px jitter
  * ease-out cubic main move with sin/cos jitter and a micro-pause
  * ~30% of the distance as overshoot then 3-6 correction steps
  * release
"""

from __future__ import annotations

import asyncio
import math
import random
import time
from dataclasses import dataclass

from playwright.async_api import CDPSession, Page


@dataclass(frozen=True)
class DragStats:
    distance: float
    duration_ms: float
    steps: int


def _ease_out_cubic(t: float) -> float:
    return 1 - (1 - t) ** 3


async def _mouse(
    cdp: CDPSession,
    kind: str,
    x: float,
    y: float,
    button: str = "left",
    click_count: int = 1,
) -> None:
    await cdp.send(
        "Input.dispatchMouseEvent",
        {
            "type": kind,
            "x": x,
            "y": y,
            "button": button,
            "clickCount": click_count,
        },
    )


async def human_drag(
    page: Page,
    handle_x: float,
    handle_y: float,
    distance: float,
    *,
    min_duration_ms: float = 650,
    max_duration_ms: float = 1400,
) -> DragStats:
    """Drag the slider handle `distance` px to the right with a human trajectory."""
    if distance <= 0:
        raise ValueError("distance must be positive")

    cdp = await page.context.new_cdp_session(page)
    rng = random.Random()
    start = time.perf_counter()

    # --- pre-moves near the handle (hover approach) ---
    for _ in range(rng.randint(1, 3)):
        px = handle_x + rng.uniform(-30, 30)
        py = handle_y + rng.uniform(-15, 15)
        await _mouse(cdp, "mouseMoved", px, py)
        await asyncio.sleep(rng.uniform(0.03, 0.09))

    press_x = handle_x + rng.uniform(-2, 2)
    press_y = handle_y + rng.uniform(-1, 1)
    await _mouse(cdp, "mouseMoved", press_x, press_y)
    await asyncio.sleep(rng.uniform(0.02, 0.06))
    await _mouse(cdp, "mousePressed", press_x, press_y, button="left", click_count=1)

    # --- main move with overshoot ---
    overshoot = distance * rng.uniform(0.22, 0.34)
    total = distance + overshoot
    duration = rng.uniform(min_duration_ms, max_duration_ms) / 1000.0

    steps = max(18, min(70, int(total / rng.uniform(3.5, 6.0))))
    micro_pause_at = rng.randint(int(steps * 0.35), int(steps * 0.6))
    prev_x, prev_y = press_x, press_y

    for i in range(1, steps + 1):
        t = i / steps
        eased = _ease_out_cubic(t)
        x = press_x + total * eased
        # organic jitter, shrinking near the end
        amp = 1.6 * (1 - t) + 0.25
        y = press_y + math.sin(t * math.pi * rng.uniform(1.5, 2.5)) * amp * rng.uniform(0.4, 1.0)
        x += rng.uniform(-0.6, 0.6) * (1 - t)
        await _mouse(cdp, "mouseMoved", x, y)
        prev_x, prev_y = x, y
        if i == micro_pause_at:
            await asyncio.sleep(rng.uniform(0.04, 0.10))
        else:
            await asyncio.sleep(duration / steps * rng.uniform(0.7, 1.3))

    # --- correction back to exact target ---
    target_x = press_x + distance
    target_y = press_y
    corrections = rng.randint(3, 6)
    for i in range(corrections):
        frac = (i + 1) / corrections
        x = prev_x + (target_x - prev_x) * frac + rng.uniform(-0.8, 0.8) * (1 - frac)
        y = prev_y + (target_y - prev_y) * frac + rng.uniform(-0.5, 0.5)
        await _mouse(cdp, "mouseMoved", x, y)
        prev_x, prev_y = x, y
        await asyncio.sleep(rng.uniform(0.02, 0.05))

    await asyncio.sleep(rng.uniform(0.03, 0.08))
    await _mouse(cdp, "mouseReleased", target_x, target_y, button="left", click_count=1)

    elapsed_ms = (time.perf_counter() - start) * 1000
    await cdp.detach()
    return DragStats(distance=distance, duration_ms=elapsed_ms, steps=steps + corrections)


def map_piece_offset_to_slider(
    piece_x: int,
    sprite_width: int,
    track_limit: float,
) -> float:
    """Convert a gap X inside the sprite image to slider drag distance (CSS px).

    Tencent scales the sprite into the widget; the safe upper bound is
    `track_limit` (not the raw DOM track width — the handle can travel past
    where the piece stops).
    """
    if sprite_width <= 0:
        raise ValueError("sprite_width must be positive")
    ratio = piece_x / sprite_width
    drag = ratio * track_limit
    return max(0.0, min(drag, track_limit))
