"""PoC capture: open the target page, trigger the captcha, and record artifacts.

Run interactively — you solve the slider by hand (or let it hang) so we can
capture background/piece images, DOM geometry, and the verify payload.

Usage:
    python scripts/record_poc.py [--headed] [--out artifacts/poc1]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from playwright.async_api import async_playwright  # noqa: E402

from tcaptcha_solver.config import settings  # noqa: E402


async def record(headed: bool, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "network").mkdir(exist_ok=True)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=not headed,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-http2",
                *(["--start-maximized"] if headed else []),
            ],
        )
        ctx = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            # headed: follow the real window (fits the user's screen);
            # headless: fixed large viewport for stable geometry
            viewport=(None if headed else {"width": 1600, "height": 1000}),
            locale=settings.locale,
        )
        page = await ctx.new_page()

        captured: list[dict] = []

        async def on_request(req) -> None:
            u = req.url
            if any(k in u for k in ("cap_union", "captcha", "getcapbysig", "tdc.js")):
                captured.append({"event": "request", "url": u, "method": req.method})

        async def on_response(resp) -> None:
            u = resp.url
            if any(k in u for k in ("cap_union", "getcapbysig", "captcha")):
                entry = {"event": "response", "url": u, "status": resp.status}
                try:
                    ct = (resp.headers or {}).get("content-type", "")
                    if "image" in ct or "jpeg" in ct or "png" in ct:
                        body = await resp.body()
                        name = f"network/{len(captured):03d}_{resp.status}.img"
                        (out / name).write_bytes(body)
                        entry["saved"] = name
                        entry["bytes"] = len(body)
                    elif "javascript" in ct or "json" in ct or "text" in ct:
                        body = await resp.body()
                        name = f"network/{len(captured):03d}.txt"
                        (out / name).write_bytes(body[:500_000])
                        entry["saved"] = name
                except Exception as exc:  # noqa: BLE001
                    entry["error"] = str(exc)
                captured.append(entry)

        page.on("request", on_request)
        page.on("response", on_response)

        print(f"→ opening {settings.target_url}")
        await page.goto(settings.target_url, wait_until="domcontentloaded")

        # Hook the TCaptcha callback
        await page.evaluate(
            """
            () => {
              window.__tcaptchaResult = null;
              window.__tcaptchaCalls = [];
              const orig = window.callbackCaptchaTencent;
              window.callbackCaptchaTencent = function (res) {
                window.__tcaptchaResult = res;
                window.__tcaptchaCalls.push(res);
                console.log('[PoC] tcaptcha callback', res);
                if (typeof orig === 'function') return orig(res);
              };
            }
            """
        )

        # Also record the verify XHR payload
        await page.evaluate(
            """
            () => {
              window.__verifyPayloads = [];
              const re = /cap_union.*verify|verify/i;
              const push = (url, body) => {
                window.__verifyPayloads.push({
                  url, body: body == null ? null : String(body).slice(0, 5000),
                });
              };
              const origOpen = XMLHttpRequest.prototype.open;
              const origSend = XMLHttpRequest.prototype.send;
              XMLHttpRequest.prototype.open = function (m, u, ...rest) {
                this.__url = u; this.__method = m;
                return origOpen.call(this, m, u, ...rest);
              };
              XMLHttpRequest.prototype.send = function (body) {
                if (this.__url && re.test(this.__url)) push(this.__url, body);
                return origSend.call(this, body);
              };
              const origFetch = window.fetch;
              window.fetch = async function (input, init) {
                const u = typeof input === 'string' ? input : (input && input.url) || '';
                if (re.test(u)) push(u, init && init.body);
                return origFetch.call(this, input, init);
              };
            }
            """
        )

        print("→ trigger captcha (captchaShow)")
        await page.evaluate("() => { if (typeof captchaShow === 'function') captchaShow(); }")
        await asyncio.sleep(3)
        (out / "00_page_after_trigger.png").write_bytes(await page.screenshot(full_page=True))

        print("⏳ waiting for captcha UI (solve it manually if headed)…")
        handle_sel = ".tc-slider-normal, #slideBlockWrapper .tc-slider-normal, .tc-btn-normal"
        wrap_sel = "#slideBlockWrapper, .tc-fg-item, .tcaptcha-gap"
        handle = None
        for _ in range(120):
            for f in page.frames:
                if f is page.main_frame:
                    continue
                handle = await f.query_selector(handle_sel)
                if handle:
                    break
            if handle:
                break
            if await page.query_selector(handle_sel):
                handle = await page.query_selector(handle_sel)
                break
            await asyncio.sleep(0.25)

        if not handle:
            print("✗ captcha handle never appeared — check network log")
        else:
            print("✓ captcha visible — capturing geometry and images")
            for i, f in enumerate(page.frames):
                if f is page.main_frame:
                    continue
                geo = await f.evaluate(
                    """
                    (sel) => {
                      const h = document.querySelector(sel.handle);
                      const w = document.querySelector(sel.wrap);
                      const imgs = [...document.querySelectorAll('img')].map(im => ({
                        src: im.src, nw: im.naturalWidth, nh: im.naturalHeight,
                        w: im.getBoundingClientRect().width,
                        h: im.getBoundingClientRect().height,
                        cls: im.className,
                      }));
                      if (!h) return {imgs};
                      const hr = h.getBoundingClientRect();
                      const wr = (w || h).getBoundingClientRect();
                      return {
                        handle: {x: hr.x, y: hr.y, w: hr.width, h: hr.height},
                        track: {x: wr.x, y: wr.y, w: wr.width, h: wr.height},
                        trackLimit: wr.width - hr.width,
                        imgs,
                      };
                    }
                    """,
                    {"handle": handle_sel, "wrap": wrap_sel},
                )
                (out / f"frame_{i}_geo.json").write_text(json.dumps(geo, indent=2))

                # save img screenshots
                for j, sel in enumerate(
                    [
                        ".tc-bg-img img",
                        ".tc-pbg-img img",
                        "#slideBlockWrapper img",
                        ".tc-fg-item img",
                    ]
                ):
                    el = await f.query_selector(sel)
                    if el:
                        try:
                            b = await el.screenshot()
                            (out / f"frame_{i}_img_{j}.png").write_bytes(b)
                            src = await el.get_attribute("src")
                            if src and src.startswith("http"):
                                resp = await page.request.get(src)
                                if resp.ok:
                                    (out / f"frame_{i}_img_{j}_src.bin").write_bytes(
                                        await resp.body()
                                    )
                        except Exception as exc:  # noqa: BLE001
                            print(f"  img {sel}: {exc}")

                # full popup screenshot
                popup = await f.query_selector(
                    "#tcaptcha, .tc-popup, [class*='tcaptcha'], [id*='tcaptcha']"
                )
                try:
                    if popup:
                        (out / f"frame_{i}_popup.png").write_bytes(await popup.screenshot())
                    else:
                        (out / f"frame_{i}_page.png").write_bytes(await page.screenshot())
                except Exception as exc:  # noqa: BLE001
                    print(f"  screenshot: {exc}")

        print("⏳ waiting up to 60s for you to solve + callback…")
        for _ in range(120):
            res = await page.evaluate("() => window.__tcaptchaResult")
            if res:
                print(f"✓ callback: {json.dumps(res)[:300]}")
                break
            await asyncio.sleep(0.5)
        else:
            print("✗ no callback yet (you may not have solved it)")

        verify = await page.evaluate("() => window.__verifyPayloads")
        (out / "verify_payloads.json").write_text(json.dumps(verify, indent=2))
        (out / "network_log.json").write_text(json.dumps(captured, indent=2))
        (out / "callback.json").write_text(
            json.dumps(await page.evaluate("() => window.__tcaptchaResult"), indent=2)
        )

        # keep page open briefly for headed inspection
        if headed:
            print("headed mode: solve manually, Enter here to close…")
            await asyncio.get_event_loop().run_in_executor(None, input)
        else:
            await asyncio.sleep(2)

        await browser.close()

    print(f"\nartifacts saved to {out}/")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true", help="open a visible browser")
    ap.add_argument("--out", default="artifacts/poc1")
    args = ap.parse_args()
    asyncio.run(record(args.headed, Path(args.out)))


if __name__ == "__main__":
    main()
