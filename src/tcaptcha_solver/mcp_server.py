"""MCP server: expose page-data fetching as a tool for AI agents.

Runs over stdio. The browsing session is created lazily on the first call and
reused afterwards, so cookies persist across calls and the challenge flow runs
at most once per process. Logs go to stderr only (stdout is the MCP channel).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Any

from mcp.server.mcpserver import MCPServer

from .config import settings
from .solver import TCaptchaSolver

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("tcaptcha_solver.mcp")

mcp = MCPServer("tcaptcha-solver")

_state_lock = asyncio.Lock()
_solver: TCaptchaSolver | None = None
_page: Any = None
_session_established = False

_MAX_CHARS = 60_000


async def _get_page() -> Any:
    global _solver, _page
    if _page is None:
        _solver = TCaptchaSolver()
        await _solver.start()
        ctx = await _solver.new_context()
        _page = await ctx.new_page()
    return _page


def _reset() -> None:
    global _solver, _page, _session_established
    _solver = _page = None
    _session_established = False


@mcp.tool()
async def fetch_page(url: str) -> dict[str, Any]:
    """Fetch a page from the platform and return its main text content.

    Opens the URL in the local browsing session, waits for it to load and
    returns the page title and body text. Cookies are reused between calls,
    so only the first call on a fresh server takes a few seconds longer.

    Args:
        url: Full URL of the page to read (http or https).
    """
    if not url.startswith(("http://", "https://")):
        raise ValueError("url must start with http:// or https://")

    global _session_established
    t0 = time.perf_counter()
    async with _state_lock:
        page = await _get_page()
        assert _solver is not None
        try:
            await page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=settings.page_load_timeout_ms,
            )
            await asyncio.sleep(1.0)  # let dynamic content settle

            if not _session_established and await page.evaluate(
                "() => typeof captchaShow === 'function'"
            ):
                # first call: establish the session the same way the HTTP
                # service does; failure is not fatal, content may be public
                result = await _solver.solve_captcha(page, trigger=True)
                _session_established = True
                if not result.ok:
                    log.warning("session setup: challenge not solved (%s)", result.error)
            elif await _solver._captcha_present(page):
                result = await _solver.solve_captcha(page, trigger=False)
                if not result.ok:
                    log.warning("on-page challenge not solved (%s)", result.error)

            title = await page.title()
            text = (await page.evaluate("() => document.body?.innerText ?? ''")) or ""
        except Exception as exc:
            if "closed" in str(exc).lower():
                _reset()
            raise

        if len(text) > _MAX_CHARS:
            text = text[:_MAX_CHARS] + "\n…[truncated]"

        return {
            "url": page.url,
            "title": title,
            "text": text,
            "chars": len(text),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        }


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()