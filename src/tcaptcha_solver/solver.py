"""Playwright-driven Tencent TCaptcha slider solving."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from .config import settings
from .gap_solver import GapResult, measure_border, piece_visual_left, solve_gap
from .human_drag import human_drag

log = logging.getLogger(__name__)

# Selectors inside the Tencent captcha iframe (verified against live DOM)
_HANDLE = ".tc-slider-normal"  # blue pill drag button
_BG = "#slideBg, .tc-bg-img"  # background layer (photo is a CSS background)
_CLOSE = "#captcha_close"  # popup close button

# Geometry probe: runs inside the captcha iframe. Returns on-screen layout or
# {found: false}. `offset` maps frame coords to main-viewport coords.
_JS_LAYOUT = """
() => {
  const q = (s) => document.querySelector(s);
  const h = q('.tc-slider-normal');
  if (!h) return {found: false};
  const hr = h.getBoundingClientRect();
  const fg = [...document.querySelectorAll('.tc-fg-item')];
  const track = fg.find((e) => e.getBoundingClientRect().width > 100);
  const piece = fg.find((e) => {
    if (e.matches('.tc-slider-normal')) return false;
    const r = e.getBoundingClientRect();
    return r.width > 40 && r.width <= 100 && r.height > 40;
  });
  const bg = q('#slideBg') || q('.tc-bg-img');
  if (!bg || !track) return {found: false};
  const br = bg.getBoundingClientRect();
  const tr = track.getBoundingClientRect();
  const fe = window.frameElement;
  const fr = fe ? fe.getBoundingClientRect() : {x: 0, y: 0};
  const cs = getComputedStyle(bg);
  const bgReady = br.height > 50 && cs.backgroundImage !== 'none'
    && parseFloat(cs.opacity || '0') > 0.9;
  const hOp = parseFloat(getComputedStyle(h).opacity || '0');
  const onScreen = hr.top >= -1 && hr.bottom <= innerHeight + 1 && fr.y > -100;
  const pr = piece ? piece.getBoundingClientRect() : null;
  const pieceReady = !piece || parseFloat(getComputedStyle(piece).opacity || '0') > 0.5;
  return {
    found: true, visible: onScreen, bgReady, pieceReady,
    ready: onScreen && hOp > 0.5 && bgReady && pieceReady,
    offset: {x: fr.x, y: fr.y},
    handle: {x: hr.x, y: hr.y, w: hr.width, h: hr.height},
    track: {x: tr.x, y: tr.y, w: tr.width, h: tr.height},
    piece: pr ? {x: pr.x, y: pr.y, w: pr.width, h: pr.height} : null,
    bg: {x: br.x, y: br.y, w: br.width, h: br.height},
    bgSize: cs.backgroundSize, bgPos: cs.backgroundPosition,
  };
}
"""


# Stealth init script. __LANGS__ is replaced per context (settings.locale);
# a bare `settings.locale` here would leak into JS as an undefined global and
# throw inside navigator.languages, killing TCaptcha's frame loader.
_INIT_SCRIPT = """
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            window.chrome = {runtime: {}};
            Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
            Object.defineProperty(navigator, 'languages', {get: () => [__LANGS__]});
            """


@dataclass
class CaptchaResult:
    """Outcome of a TCaptcha solve: verify payload on success."""

    ok: bool
    error: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    rounds: int = 0
    elapsed_ms: float = 0.0


class TCaptchaSolver:
    """Playwright-driven solver for Tencent TCaptcha slider challenges."""

    def __init__(self) -> None:
        self._pw: Any = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()
        self._last_solve_at = 0.0

    # ------------------------------------------------------------------ setup

    async def start(self) -> None:
        if self._browser:
            return
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=settings.headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-http2",
                "--no-default-browser-check",
                "--no-first-run",
            ],
        )
        log.info("browser started (headless=%s)", settings.headless)

    async def stop(self) -> None:
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._pw:
            await self._pw.stop()
            self._pw = None

    async def new_context(self) -> BrowserContext:
        assert self._browser is not None
        # device_scale_factor=2 is required in headed mode on HiDPI displays:
        # the cross-origin TCaptcha iframe resolves its meta viewport
        # `width=device-width` against physical pixels / emulated dpr, so with
        # dpr=1 on a Retina screen the inner layout becomes 720x720 inside a
        # 360x360 iframe (slider clipped away). With dpr=2 it lays out at 360
        # like headless does.
        ctx = await self._browser.new_context(
            user_agent=settings.user_agent,
            viewport={"width": settings.viewport_width, "height": settings.viewport_height},
            device_scale_factor=2,
            locale=settings.locale,
            java_script_enabled=True,
        )
        await ctx.add_init_script(
            _INIT_SCRIPT.replace(
                "__LANGS__", ", ".join(f"'{loc}'" for loc in (settings.locale, "en"))
            )
        )
        return ctx

    # ---------------------------------------------------------------- captcha

    async def solve_captcha(
        self,
        page: Page,
        *,
        trigger: bool = True,
        rounds: int = 3,
        debug_dir: Path | None = None,
    ) -> CaptchaResult:
        """Solve the TCaptcha on `page` until verify returns errorCode 0.

        Works on any page where the captcha popup can appear; triggers
        `captchaShow()` once if the popup is not already present. Returns the
        verify-response payload on success.
        """
        t0 = time.perf_counter()
        if not self._browser:
            await self.start()

        async with self._lock:
            wait = settings.min_seconds_between_solves - (
                time.monotonic() - self._last_solve_at
            )
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_solve_at = time.monotonic()

        if trigger and not await self._captcha_present(page):
            await self._show_captcha(page)

        last_error = "unknown"
        for rnd in range(1, rounds + 1):
            loop = asyncio.get_running_loop()
            verify: asyncio.Future[dict[str, Any]] = loop.create_future()

            def on_response(resp: Any, future: asyncio.Future[dict[str, Any]] = verify) -> (
                None
            ):
                if "cap_union_new_verify" not in resp.url or future.done():
                    return

                async def grab() -> None:
                    try:
                        body = await resp.text()
                    except Exception:  # noqa: BLE001
                        return
                    try:
                        data = json.loads(body)
                    except Exception:  # noqa: BLE001
                        data = {"raw": body}
                    if not future.done():
                        future.set_result(data)

                asyncio.create_task(grab())

            page.on("response", on_response)
            try:
                ok, err = await self._solve_slider(page, debug_dir=debug_dir)
                if not ok:
                    return CaptchaResult(
                        ok=False,
                        error=err,
                        rounds=rnd,
                        elapsed_ms=(time.perf_counter() - t0) * 1000,
                    )
                try:
                    payload = await asyncio.wait_for(
                        verify, timeout=settings.captcha_timeout_ms / 1000
                    )
                except TimeoutError:
                    last_error = "verify response timeout"
                    log.warning("round %d: %s", rnd, last_error)
                    continue
            finally:
                page.remove_listener("response", on_response)

            code = str(payload.get("errorCode", ""))
            if code == "0":
                return CaptchaResult(
                    ok=True,
                    payload=payload,
                    rounds=rnd,
                    elapsed_ms=(time.perf_counter() - t0) * 1000,
                )
            last_error = f"verify rejected: errorCode={code}"
            log.warning("round %d: %s", rnd, last_error)
            await asyncio.sleep(1.2)  # let TCaptcha reset the challenge

        return CaptchaResult(
            ok=False,
            error=last_error,
            rounds=rounds,
            elapsed_ms=(time.perf_counter() - t0) * 1000,
        )

    async def _captcha_present(self, page: Page) -> bool:
        for frame in page.frames:
            if frame is page.main_frame:
                continue
            try:
                if await frame.evaluate(
                    "() => !!document.querySelector('.tc-slider-normal')"
                ):
                    return True
            except Exception:  # noqa: BLE001 — detached frame
                continue
        return False

    @staticmethod
    async def _show_captcha(page: Page, *, wait_ready: float = 10.0) -> bool:
        """Call captchaShow(), waiting until the page and captcha loader are ready.

        Two races to avoid: `tcentCaptcha.js` may not have run yet right after
        navigation (the call is silently skipped), and calling `show()` the
        instant the loader defines it — before `document.readyState` is
        `complete` — makes the popup silently never appear. Returns True if
        the call was made.
        """
        start = time.monotonic()
        deadline = start + wait_ready
        while time.monotonic() < deadline:
            try:
                ready = await page.evaluate(
                    "() => typeof captchaShow === 'function'"
                    " && document.readyState === 'complete'"
                )
            except Exception:  # noqa: BLE001 — page may navigate away
                return False
            if ready and time.monotonic() - start >= 2.0:
                await page.evaluate("() => captchaShow()")
                return True
            await asyncio.sleep(0.25)
        return False

    # ---------------------------------------------------------------- slider

    @staticmethod
    async def _bg_image_bytes(page: Page, frame: Any, bg_el: Any) -> bytes:
        """Raw background bytes, preferring the CSS image over an element shot.

        The element screenshot also captures the piece/track painted on top of
        the background, which makes the detector find the piece instead of the
        notch. Fetching the CSS url avoids that contamination entirely.
        """
        try:
            css = await bg_el.evaluate("el => getComputedStyle(el).backgroundImage || ''")
            m = re.search(r"url\([\"']?(.*?)[\"']?\)", css)
            if m and m.group(1).startswith("http"):
                resp = await page.request.get(m.group(1), timeout=10_000)
                if resp.ok:
                    body = await resp.body()
                    if len(body) > 1000:
                        return body
        except Exception:  # noqa: BLE001
            log.debug("bg url fetch failed; falling back to element shot")
        # Fallback: hide overlapping controls, shoot, restore
        await frame.evaluate(
            """
            () => {
              window.__tcHid = [];
              for (const s of ['.tc-fg-item', '.tc-slider-normal']) {
                for (const e of document.querySelectorAll(s)) {
                  window.__tcHid.push([e, e.style.visibility]);
                  e.style.visibility = 'hidden';
                }
              }
            }
            """
        )
        try:
            return await bg_el.screenshot()
        finally:
            await frame.evaluate(
                """() => {
                  for (const [e, v] of window.__tcHid || []) e.style.visibility = v;
                  window.__tcHid = [];
                }"""
            )

    async def _solve_slider(
        self, page: Page, *, debug_dir: Path | None = None
    ) -> tuple[bool, str | None]:
        """Find the on-screen captcha iframe, detect the gap, drag the handle."""
        deadline = time.monotonic() + settings.captcha_timeout_ms / 1000
        geo: dict[str, Any] | None = None
        frame: Any = None
        overflow_since: float | None = None
        absent_since: float | None = None
        retriggers = 0

        while time.monotonic() < deadline:
            state: dict[str, Any] | None = None
            state_frame: Any = None
            for f in page.frames:
                if f is page.main_frame:
                    continue
                try:
                    g = await f.evaluate(_JS_LAYOUT)
                except Exception:  # noqa: BLE001
                    continue
                if g and g.get("found"):
                    state, state_frame = g, f
                    if g.get("ready"):
                        geo, frame = g, f
                        break
            if geo:
                break

            now = time.monotonic()
            if state is None:
                # popup never appeared (first captchaShow() may have raced the
                # loader or the challenge silently failed) -> ask again
                if absent_since is None:
                    absent_since = now
                elif now - absent_since > 4.0 and retriggers < 3:
                    retriggers += 1
                    log.warning("captcha popup absent; re-triggering (%d)", retriggers)
                    await self._show_captcha(page, wait_ready=3.0)
                    absent_since = None
                    await asyncio.sleep(1.0)
                    continue
                await asyncio.sleep(0.25)
                continue
            absent_since = None
            if not state.get("visible"):
                # slider clipped outside the fixed 360x360 popup -> new challenge
                if overflow_since is None:
                    overflow_since = now
                elif now - overflow_since > 1.5 and state_frame is not None:
                    log.warning("captcha slider clipped; requesting a new challenge")
                    try:
                        await state_frame.click(_CLOSE, timeout=2000)
                    except Exception:  # noqa: BLE001
                        pass
                    await page.evaluate(
                        "() => { if (typeof captchaShow === 'function') captchaShow(); }"
                    )
                    overflow_since = None
                    await asyncio.sleep(1.0)
            else:
                overflow_since = None
            await asyncio.sleep(0.25)

        if not geo or frame is None:
            return False, "captcha slider not visible (missing or clipped in popup)"

        # cross-origin captcha iframe -> window.frameElement is null inside it,
        # so read the iframe box from the main frame (viewport coords for CDP)
        offset_x = offset_y = 0.0
        for el in await page.query_selector_all("iframe"):
            box = await el.bounding_box()
            if box and box["y"] > -100 and box["width"] >= 200 and box["height"] >= 100:
                offset_x, offset_y = box["x"], box["y"]
                break
        else:
            return False, "captcha iframe box not found"

        # background may still be painting right after bgReady -> retry detection
        gap: GapResult | None = None
        bg_bytes = b""
        for _ in range(6):
            bg_el = await frame.query_selector(_BG)
            if not bg_el:
                return False, "captcha background not found"
            bg_bytes = await self._bg_image_bytes(page, frame, bg_el)
            gap = solve_gap(bg_bytes, None, min_confidence=settings.gap_min_confidence)
            if gap.ok:
                break
            await asyncio.sleep(0.4)
        assert gap is not None
        log.info(
            "gap x=%s conf=%.2f method=%s (bg=%dB)",
            gap.x,
            gap.confidence,
            gap.method,
            len(bg_bytes),
        )
        if debug_dir is not None and bg_bytes:
            debug_dir.mkdir(parents=True, exist_ok=True)
            (debug_dir / "bg_used.png").write_bytes(bg_bytes)
        if not gap.ok:
            return False, f"gap not detected (method={gap.method})"

        track = geo["track"]
        handle = geo["handle"]
        bg = geo["bg"]
        piece = geo.get("piece")

        # image px -> CSS px via decoded width (bg is "100% auto", so X scales
        # uniformly); target the outer edge of the notch (dark core minus the
        # bright outline it is drawn with)
        scale = (gap.img_w / bg["w"]) if gap.img_w and bg["w"] else 1.0
        border = measure_border(bg_bytes, gap)
        target_css = (gap.x - border) / scale

        # piece graphic start: the sprite is inset inside its DOM box, so diff
        # a shot with the piece against a clean shot to get the true left edge
        start_css = (piece["x"] - bg["x"]) if piece else (handle["x"] - track["x"])
        if piece and bg_el is not None:
            try:
                shot_with = await bg_el.screenshot()
                await frame.evaluate(
                    """() => {
                      window.__tcHid = [];
                      for (const e of document.querySelectorAll('.tc-fg-item')) {
                        if (e.matches('.tc-slider-normal')) continue;
                        window.__tcHid.push([e, e.style.visibility]);
                        e.style.visibility = 'hidden';
                      }
                    }"""
                )
                try:
                    shot_clean = await bg_el.screenshot()
                finally:
                    await frame.evaluate(
                        """() => {
                          for (const [e, v] of window.__tcHid || []) e.style.visibility = v;
                          window.__tcHid = [];
                        }"""
                    )
                vl = piece_visual_left(
                    shot_with,
                    shot_clean,
                    piece["x"] - bg["x"],
                    piece["y"] - bg["y"],
                    piece["w"],
                    piece["h"],
                    bg["w"],
                )
                if vl is not None:
                    start_css = vl
            except Exception:  # noqa: BLE001
                log.debug("piece visual measurement failed; using DOM box")

        track_limit = float(track["w"]) - float(handle["w"])
        if track_limit <= 10:
            track_limit = float(track["w"]) * 0.9
        distance = max(4.0, min(target_css - start_css, track_limit))
        if debug_dir is not None:
            debug_dir.mkdir(parents=True, exist_ok=True)
            (debug_dir / "bg_used.png").write_bytes(bg_bytes)
            (debug_dir / "geo.json").write_text(
                json.dumps(
                    {
                        "gap": gap.__dict__,
                        "geo": geo,
                        "border_img_px": border,
                        "target_css": target_css,
                        "start_css": start_css,
                        "distance": distance,
                        "track_limit": track_limit,
                    },
                    indent=2,
                )
            )

        # iframe content coords -> main viewport coords (CDP mouse is viewport-based)
        hx = offset_x + handle["x"] + handle["w"] / 2
        hy = offset_y + handle["y"] + handle["h"] / 2
        log.info(
            "drag distance=%.1f target=%.1f start=%.1f border=%d handle=(%.0f,%.0f)",
            distance,
            target_css,
            start_css,
            border,
            hx,
            hy,
        )

        await human_drag(page, hx, hy, distance)
        await asyncio.sleep(0.6)
        return True, None
