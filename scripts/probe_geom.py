"""Measure exact piece-graphic and notch geometry vs DOM rects (one live run)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from tcaptcha_solver.config import settings  # noqa: E402
from tcaptcha_solver.solver import TCaptchaSolver  # noqa: E402


def decode(data: bytes) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)


async def main() -> None:
    out = Path("artifacts/geom")
    out.mkdir(parents=True, exist_ok=True)

    solver = TCaptchaSolver()
    await solver.start()
    assert solver._browser is not None
    ctx = await solver.new_context()
    page = await ctx.new_page()
    await page.goto(
        settings.target_url,
        wait_until="domcontentloaded",
        timeout=settings.page_load_timeout_ms,
    )
    await page.evaluate("() => { if (typeof captchaShow === 'function') captchaShow(); }")

    frame = None
    diag: list[str] = []
    for i in range(80):
        seen = False
        for f in page.frames:
            if f is page.main_frame:
                continue
            try:
                g = await f.evaluate(
                    """
                    () => {
                      const h = document.querySelector('.tc-slider-normal');
                      if (!h) return {step: 'no-handle'};
                      const hr = h.getBoundingClientRect();
                      const hOp = parseFloat(getComputedStyle(h).opacity || '0');
                      const dots = document.querySelector('.tc-loading-dots');
                      const dotsCss = dots ? getComputedStyle(dots) : null;
                      const piece = [...document.querySelectorAll('.tc-fg-item')]
                        .find((e) => !e.matches('.tc-slider-normal')
                          && e.getBoundingClientRect().width > 40);
                      const pieceOp = piece
                        ? parseFloat(getComputedStyle(piece).opacity || '0') : -1;
                      const bgEl = document.querySelector('#slideBg')
                        || document.querySelector('.tc-bg-img');
                      const bgReady = !!bgEl
                        && getComputedStyle(bgEl).backgroundImage !== 'none';
                      return {
                        step: 'state',
                        top: +hr.top.toFixed(1), hOp,
                        dotsVis: dotsCss ? dotsCss.visibility : 'absent',
                        dotsDisp: dotsCss ? dotsCss.display : 'absent',
                        dotsOp: dotsCss ? parseFloat(dotsCss.opacity || '0') : -1,
                        pieceOp, bgReady,
                      };
                    }
                    """
                )
            except Exception:  # noqa: BLE001
                continue
            seen = True
            if isinstance(g, dict) and g.get("step") == "state":
                ok = (
                    g["top"] >= 0
                    and g["hOp"] > 0.5
                    and (g["pieceOp"] == -1 or g["pieceOp"] > 0.5)
                    and g["bgReady"]
                )
                if ok:
                    frame = f
                    break
                if i % 4 == 0:
                    diag.append(f"t={i * 0.25:.1f}s {g}")
        if frame:
            break
        if not seen and i % 4 == 0:
            diag.append(f"t={i * 0.25:.1f}s frames={[fr.url[:60] for fr in page.frames[1:]]}")
        await asyncio.sleep(0.25)
    if frame is None:
        for d in diag[-8:]:
            print(d)
        raise AssertionError("captcha frame fully loaded not found")
    await asyncio.sleep(0.4)

    # all candidate element rects inside the frame
    rects = await frame.evaluate(
        """
        () => {
          const out = [];
          for (const e of document.querySelectorAll('*')) {
            const r = e.getBoundingClientRect();
            if (r.width >= 20 && r.width <= 140 && r.height >= 20 && r.height <= 140) {
              const cs = getComputedStyle(e);
              out.push({
                tag: e.tagName, cls: e.className && String(e.className).slice(0, 60),
                id: e.id, x: +r.x.toFixed(1), y: +r.y.toFixed(1),
                w: +r.width.toFixed(1), h: +r.height.toFixed(1),
                bg: (cs.backgroundImage || '').slice(0, 90),
                vis: cs.visibility, op: cs.opacity,
              });
            }
          }
          return out;
        }
        """
    )
    (out / "rects.json").write_text(json.dumps(rects, indent=2))

    bg_el = await frame.query_selector("#slideBg, .tc-bg-img")
    assert bg_el is not None

    # A: with overlays, B: overlays hidden -> diff gives the piece graphic
    shot_a = await bg_el.screenshot()
    await frame.evaluate(
        """() => {
          window.__hid = [];
          for (const s of ['.tc-fg-item', '.tc-slider-normal']) {
            for (const e of document.querySelectorAll(s)) {
              window.__hid.push([e, e.style.visibility]);
              e.style.visibility = 'hidden';
            }
          }
        }"""
    )
    shot_b = await bg_el.screenshot()
    await frame.evaluate(
        """() => { for (const [e, v] of window.__hid || []) e.style.visibility = v; }"""
    )
    (out / "bg_with.png").write_bytes(shot_a)
    (out / "bg_clean.png").write_bytes(shot_b)

    a, b = decode(shot_a), decode(shot_b)
    if a.ndim == 3:
        a = cv2.cvtColor(a[:, :, :3], cv2.COLOR_BGR2GRAY)
    if b.ndim == 3:
        b = cv2.cvtColor(b[:, :, :3], cv2.COLOR_BGR2GRAY)
    d = cv2.absdiff(a, b)
    ys, xs = np.where(d > 25)
    piece_diff = None
    if len(xs):
        piece_diff = {
            "x": int(xs.min()), "y": int(ys.min()),
            "w": int(xs.max() - xs.min() + 1), "h": int(ys.max() - ys.min() + 1),
        }

    # raw css image + notch detection (dark core and bright border)
    css = await bg_el.evaluate("el => getComputedStyle(el).backgroundImage")
    import re

    m = re.search(r"url\([\"']?(.*?)[\"']?\)", css)
    raw = b""
    if m and m.group(1).startswith("http"):
        resp = await page.request.get(m.group(1), timeout=10_000)
        if resp.ok:
            raw = await resp.body()
    (out / "raw.bin").write_bytes(raw)
    img = decode(raw)
    gray = cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    thr = int(max(30, blur.mean() * 0.55))
    _, binary = cv2.threshold(blur, thr, 255, cv2.THRESH_BINARY_INV)
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    notch = None
    best = None
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w * h < 400 or w < 15 or h < 15:
            continue
        if w > gray.shape[1] * 0.6 or h > gray.shape[0] * 0.6:
            continue
        if x <= 1 or y <= 1 or x + w >= gray.shape[1] - 1 or y + h >= gray.shape[0] - 1:
            continue
        aspect = w / h
        if not 0.5 <= aspect <= 2.2:
            continue
        fill = cv2.contourArea(c) / (w * h)
        if fill < 0.55:
            continue
        score = w * h * fill
        if best is None or score > best[0]:
            best = (score, x, y, w, h)
    if best:
        _, x, y, w, h = best
        notch = {"x": x, "y": y, "w": w, "h": h}
        # white border ring: bright pixels within a padded box around the notch
        pad = 14
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1 = min(gray.shape[1], x + w + pad)
        y1 = min(gray.shape[0], y + h + pad)
        roi = gray[y0:y1, x0:x1]
        bright = (roi > 235).astype(np.uint8)
        bc, _ = cv2.findContours(bright, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        ring = None
        for c in bc:
            cx, cy, cw, ch = cv2.boundingRect(c)
            # ring must surround the notch core
            if cw >= w * 0.7 and ch >= h * 0.7 and cw <= w + 2 * pad and ch <= h + 2 * pad:
                ring = {"x": int(x0 + cx), "y": int(y0 + cy), "w": int(cw), "h": int(ch)}
                break
        notch["ring"] = ring

    result = {"piece_diff": piece_diff, "notch": notch, "raw_shape": list(img.shape)}
    (out / "result.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    print("rects:", json.dumps(rects, indent=2)[:3000])

    await ctx.close()
    await solver.stop()


if __name__ == "__main__":
    asyncio.run(main())
