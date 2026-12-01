"""Dump computed styles of the TCaptcha popup/iframe chain (headed or not)."""

from __future__ import annotations

import asyncio
import json
import logging

from tcaptcha_solver.config import settings
from tcaptcha_solver.solver import TCaptchaSolver

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

_JS_CHAIN = """
() => {
  const out = [];
  let el = document.querySelector('#tcaptcha_iframe_dy') || document.querySelector('iframe');
  while (el && el !== document.documentElement) {
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    out.push({
      tag: el.tagName, id: el.id, cls: String(el.className).slice(0, 80),
      rect: {x: r.x, y: r.y, w: r.width, h: r.height},
      style: {
        width: cs.width, height: cs.height, transform: cs.transform,
        zoom: cs.zoom, overflow: cs.overflow, position: cs.position,
        left: cs.left, top: cs.top, maxWidth: cs.maxWidth, maxHeight: cs.maxHeight,
        scale: cs.scale,
      },
      attrs: {
        width: el.getAttribute('width'), height: el.getAttribute('height'),
        styleAttr: (el.getAttribute('style') || '').slice(0, 300),
      },
    });
    el = el.parentElement;
  }
  return {dpr: devicePixelRatio, innerW: innerWidth, innerH: innerHeight,
          outerW: outerWidth, outerH: outerHeight, chain: out};
}
"""

_JS_IFRAME_INNER = """
() => {
  const de = document.documentElement;
  const cs = getComputedStyle(de);
  const b = document.body ? getComputedStyle(document.body) : null;
  return {
    innerW: innerWidth, innerH: innerHeight, dpr: devicePixelRatio,
    docW: de.clientWidth, docH: de.clientHeight,
    html: {zoom: cs.zoom, transform: cs.transform, width: cs.width},
    body: b ? {zoom: b.zoom, transform: b.transform, width: b.width} : null,
    vv: window.visualViewport ? {
      w: window.visualViewport.width, h: window.visualViewport.height,
      scale: window.visualViewport.scale, offsetLeft: window.visualViewport.offsetLeft,
      offsetTop: window.visualViewport.offsetTop,
    } : null,
    meta: [...document.querySelectorAll('meta[name=viewport]')].map(m => m.content),
  };
}
"""


async def main() -> None:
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

    report = {
        "main": await page.evaluate(_JS_CHAIN),
        "inner": None,
    }
    for f in page.frames:
        if f is page.main_frame:
            continue
        try:
            report["inner"] = await f.evaluate(_JS_IFRAME_INNER)
            break
        except Exception:  # noqa: BLE001
            continue
    print(json.dumps(report, indent=2))

    await ctx.close()
    await solver.stop()


if __name__ == "__main__":
    asyncio.run(main())
