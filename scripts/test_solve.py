"""Headless dry-run: open the target page, show TCaptcha, solve via solve_captcha().

No credentials needed — verifies gap detection + human drag + verify round-trip.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from tcaptcha_solver.config import settings
from tcaptcha_solver.solver import TCaptchaSolver

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


async def main() -> None:
    out = Path("artifacts/solve_test")
    out.mkdir(parents=True, exist_ok=True)

    solver = TCaptchaSolver()
    await solver.start()
    assert solver._browser is not None
    ctx = await solver.new_context()
    page = await ctx.new_page()

    net_log: list[dict] = []

    def on_request(req) -> None:
        if any(k in req.url for k in ("verify", "cap_union", "getcapbysig")):
            try:
                net_log.append({"url": req.url, "method": req.method,
                                "post": (req.post_data or "")[:4000]})
            except Exception:  # noqa: BLE001
                pass

    page.on("request", on_request)

    await page.goto(
        settings.target_url,
        wait_until="domcontentloaded",
        timeout=settings.page_load_timeout_ms,
    )

    t0 = time.perf_counter()
    result = await solver.solve_captcha(page, trigger=True, debug_dir=out)
    print(
        f"solve_captcha: ok={result.ok} err={result.error} rounds={result.rounds} "
        f"({time.perf_counter() - t0:.1f}s)"
    )
    print("payload:", json.dumps(result.payload)[:500])
    try:
        (out / "page_after.png").write_bytes(await page.screenshot())
    except Exception as exc:  # noqa: BLE001 — page may have navigated
        print("screenshot failed:", exc)

    (out / "result.json").write_text(
        json.dumps(
            {
                "ok": result.ok,
                "error": result.error,
                "rounds": result.rounds,
                "elapsed_ms": result.elapsed_ms,
                "payload": result.payload,
            },
            indent=2,
        )
    )
    (out / "net.json").write_text(json.dumps(net_log, indent=2))
    print("net events:", len(net_log))
    for e in net_log:
        print("  net:", e["method"], e["url"][:120])

    await ctx.close()
    await solver.stop()


if __name__ == "__main__":
    asyncio.run(main())
