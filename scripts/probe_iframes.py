"""Dump every iframe box + layout state while the captcha is open (headed or not)."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from tcaptcha_solver.config import settings
from tcaptcha_solver.solver import TCaptchaSolver

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

_JS_ALL = """
() => {
  const out = [];
  for (const f of document.querySelectorAll('iframe')) {
    const r = f.getBoundingClientRect();
    out.push({id: f.id, name: f.name, cls: f.className,
              x: r.x, y: r.y, w: r.width, h: r.height,
              display: getComputedStyle(f).display,
              visibility: getComputedStyle(f).visibility});
  }
  return out;
}
"""

_JS_INNER = """
() => {
  const h = document.querySelector('.tc-slider-normal');
  const bg = document.querySelector('#slideBg') || document.querySelector('.tc-bg-img');
  const fg = [...document.querySelectorAll('.tc-fg-item')].map((e) => {
    const r = e.getBoundingClientRect();
    return {cls: e.className, x: r.x, y: r.y, w: r.width, h: r.height,
            op: getComputedStyle(e).opacity};
  });
  return {
    innerW: innerWidth, innerH: innerHeight,
    dpr: devicePixelRatio,
    handle: h ? (() => { const r = h.getBoundingClientRect();
      return {x: r.x, y: r.y, w: r.width, h: r.height, op: getComputedStyle(h).opacity}; })()
      : null,
    bg: bg ? (() => { const r = bg.getBoundingClientRect();
      return {x: r.x, y: r.y, w: r.width, h: r.height}; })() : null,
    fg,
  };
}
"""


async def main() -> None:
    out = Path("artifacts/iframe_probe")
    out.mkdir(parents=True, exist_ok=True)

    solver = TCaptchaSolver()
    await solver.start()
    ctx = await solver.new_context()
    page = await ctx.new_page()
    await page.goto(
        settings.target_url,
        wait_until="domcontentloaded",
        timeout=settings.page_load_timeout_ms,
    )
    await page.evaluate("() => { if (typeof captchaShow === 'function') captchaShow(); }")

    # wait for a captcha frame with handle
    for _ in range(60):
        for f in page.frames:
            if f is page.main_frame:
                continue
            try:
                if await f.evaluate("() => !!document.querySelector('.tc-slider-normal')"):
                    break
            except Exception:  # noqa: BLE001
                continue
        else:
            await asyncio.sleep(0.25)
            continue
        break
    await asyncio.sleep(1.5)

    report: dict = {"main_iframes": await page.evaluate(_JS_ALL), "frames": []}
    for i, f in enumerate(page.frames):
        if f is page.main_frame:
            continue
        entry: dict = {"url": f.url[:200]}
        try:
            entry["layout"] = await f.evaluate(_JS_INNER)
        except Exception as exc:  # noqa: BLE001
            entry["layout_error"] = str(exc)
        report["frames"].append(entry)
        try:
            (out / f"frame_{i}.png").write_bytes(await f.page.screenshot())
        except Exception:  # noqa: BLE001
            pass

    try:
        (out / "page.png").write_bytes(await page.screenshot())
    except Exception:  # noqa: BLE001
        pass
    (out / "report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))

    await ctx.close()
    await solver.stop()


if __name__ == "__main__":
    asyncio.run(main())
