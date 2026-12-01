"""Dump TCaptcha popup geometry + computed styles (headless)."""

import asyncio
import json
import sys
from pathlib import Path

from playwright.async_api import async_playwright

from tcaptcha_solver.config import settings


async def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "artifacts/inspect")
    out.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--disable-http2"],
        )
        ctx = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1600, "height": 1000},
            locale=settings.locale,
        )
        page = await ctx.new_page()
        for attempt in range(4):
            try:
                await page.goto(
                    settings.target_url,
                    wait_until="domcontentloaded",
                    timeout=45000,
                )
                break
            except Exception as exc:  # noqa: BLE001
                print(f"goto attempt {attempt + 1} failed: {type(exc).__name__}")
                if attempt == 3:
                    raise
                await asyncio.sleep(45)
        await asyncio.sleep(1)
        await page.evaluate("() => { if (typeof captchaShow === 'function') captchaShow(); }")

        # wait for the VISIBLE TCaptcha popup (skip the hidden 300x150 preloader)
        iframe_el = None
        for _ in range(80):
            for el in await page.query_selector_all("iframe"):
                box = await el.bounding_box()
                if not box or box["y"] < -100 or box["width"] < 200 or box["height"] < 100:
                    continue  # off-screen preloader (tcaptcha_iframe_dy at top:-1e6)
                iframe_el = el
                break
            if iframe_el:
                break
            await asyncio.sleep(0.25)
        if not iframe_el:
            for el in await page.query_selector_all("iframe"):
                src = (await el.get_attribute("src")) or ""
                box = await el.bounding_box()
                print("iframe:", src[:120], "box:", box)
            print("✗ no visible captcha iframe")
            await browser.close()
            return

        all_iframes = await page.evaluate(
            """
            () => [...document.querySelectorAll('iframe')].map(e => {
              const r = e.getBoundingClientRect();
              return {id: e.id, src: (e.src || '').slice(0, 140),
                      rect: {x: r.x, y: r.y, w: r.width, h: r.height}};
            })
            """
        )

        page_info = await page.evaluate(
            """
            () => {
              const ifr = [...document.querySelectorAll('iframe')].find(e => {
                const r = e.getBoundingClientRect();
                return r.y > -100 && r.width >= 200 && r.height >= 100;
              });
              const chain = [];
              let n = ifr;
              while (n && n.nodeType === 1) {
                const cs = getComputedStyle(n);
                const r = n.getBoundingClientRect();
                chain.push({
                  tag: n.tagName, id: n.id, cls: String(n.className).slice(0, 120),
                  rect: {x: r.x, y: r.y, w: r.width, h: r.height},
                  style: {
                    position: cs.position, top: cs.top, left: cs.left,
                    transform: cs.transform, width: cs.width, height: cs.height,
                    zoom: cs.zoom, display: cs.display, overflow: cs.overflow,
                  },
                });
                n = n.parentElement;
              }
              return {
                innerW: innerWidth, innerH: innerHeight,
                dpr: devicePixelRatio,
                scrollX, scrollY,
                docH: document.documentElement.scrollHeight,
                bodyH: document.body.scrollHeight,
                iframes: [...document.querySelectorAll('iframe')].map(e => {
                  const r = e.getBoundingClientRect();
                  return {id: e.id, rect: {x: r.x, y: r.y, w: r.width, h: r.height}};
                }),
                chain,
              };
            }
            """
        )
        page_info["all_iframes_pre"] = all_iframes
        print(json.dumps(page_info, indent=2, ensure_ascii=False))
        (out / "page_chain.json").write_text(json.dumps(page_info, indent=2, ensure_ascii=False))

        # pick the frame that actually renders the captcha (not the 300x150 preloader)
        frame = None
        for _ in range(40):
            for f in page.frames:
                if f is page.main_frame:
                    continue
                try:
                    info = await f.evaluate(
                        "() => ({w: innerWidth, h: innerHeight,"
                        " has: !!document.querySelector('.tc-captcha, .tc-slider-normal')})"
                    )
                except Exception:  # noqa: BLE001
                    continue
                if info["has"] or (info["w"], info["h"]) != (300, 150):
                    frame = f
                    break
            if frame:
                break
            await asyncio.sleep(0.25)
        if frame is None:
            print("✗ no rendered captcha frame")
            await browser.close()
            return
        await asyncio.sleep(2)  # let bg image + slider settle
        frame_info = await frame.evaluate(
            """
            () => {
              const els = [...document.querySelectorAll('body *')].map(e => {
                const r = e.getBoundingClientRect();
                if (r.width === 0 && r.height === 0) return null;
                const cs = getComputedStyle(e);
                const src = e.tagName === 'IMG' ? (e.currentSrc || e.src || '') : '';
                return {
                  tag: e.tagName, id: e.id,
                  cls: String(e.className).slice(0, 60),
                  rect: {x: +r.x.toFixed(1), y: +r.y.toFixed(1),
                         w: +r.width.toFixed(1), h: +r.height.toFixed(1)},
                  pos: cs.position, disp: cs.display, vis: cs.visibility,
                  nat: e.tagName === 'IMG' ? [e.naturalWidth, e.naturalHeight] : undefined,
                  src: src.slice(0, 90),
                };
              }).filter(Boolean).sort((a, b) => a.rect.y - b.rect.y || a.rect.x - b.rect.x);
              return {
                innerW: innerWidth, innerH: innerHeight,
                docH: document.documentElement.scrollHeight,
                rootFont: getComputedStyle(document.documentElement).fontSize,
                bodyFont: getComputedStyle(document.body).fontSize,
                els,
              };
            }
            """
        )
        print(json.dumps(frame_info, indent=2, ensure_ascii=False))
        (out / "frame_info.json").write_text(json.dumps(frame_info, indent=2, ensure_ascii=False))

        (out / "page.png").write_bytes(await page.screenshot(full_page=False))
        (out / "page_full.png").write_bytes(await page.screenshot(full_page=True))
        if iframe_el:
            (out / "popup.png").write_bytes(await iframe_el.screenshot())

        await browser.close()
    print(f"✓ wrote {out}/")


if __name__ == "__main__":
    asyncio.run(main())
