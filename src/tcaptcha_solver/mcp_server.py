"""MCP server: data tools for AI agents (page fetching, session login).

Runs over stdio. The browsing session is created lazily on the first call and
reused afterwards, so cookies persist across calls and the challenge flow runs
at most once per process. Logs go to stderr only (stdout is the MCP channel).
Credentials come from tool params or local config and are never returned
or logged.

Usage errors are RETURNED as {ok: false, error: "..."} — the MCP SDK wraps
raised exceptions into a generic "Error executing tool <name>" that hides the
message from callers (full traceback lands on this server's stderr).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Any, Literal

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
        return {"ok": False, "error": "url must start with http:// or https://"}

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
            "ok": True,
            "url": page.url,
            "title": title,
            "text": text,
            "chars": len(text),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        }


# First short visible line that looks like a rejected-login message. Only
# site-provided text is ever returned — never field values.
_LOGIN_ERROR_JS = """
() => {
  const lines = (document.body?.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
  return lines.find(s =>
    s.length < 200 && /(incorret|inv[áa]lid|n[ãa]o encontr|bloquead|expirad|negad)/i.test(s)
  ) || null;
}
"""

Outcome = tuple[Literal["ok", "error", "pending"], str]


async def _login_outcome(page: Any, timeout: float) -> Outcome:
    """Poll the post-submit outcome.

    Only a fully loaded page counts: during navigation the DOM has no form
    yet, which would look like a success. Success = loaded page without the
    password field (logged-in view); rejection = the form comes back (the
    site shows no visible error message, it just returns to the form).
    """
    t0 = time.monotonic()
    deadline = t0 + timeout
    while time.monotonic() < deadline:
        try:
            if await page.evaluate("() => document.readyState") == "complete":
                if not await page.locator('input[type="password"]').count():
                    return "ok", "logged in"
                err = await page.evaluate(_LOGIN_ERROR_JS)
                if err:
                    return "error", str(err)
                if time.monotonic() - t0 > 4.0:
                    return "error", "login failed — returned to the login form"
        except Exception:  # noqa: BLE001 — navigation destroyed the context; retry
            pass
        await asyncio.sleep(0.5)
    return "pending", ""


@mcp.tool()
async def login(
    url: str = "", username: str = "", password: str = ""
) -> dict[str, Any]:
    """Log in on the platform with explicit or locally configured credentials.

    Fills the login form, handles any challenge that appears on the way and
    checks the outcome. Pass username and password to use specific
    credentials, or leave both empty to use the ones configured in the
    local service .env. Credentials are never returned or logged.
    Returns {ok, message, credentials_source, elapsed_ms}; usage problems
    come back as {ok: false, error: "..."}.

    Args:
        url: Page with the login form (falls back to the configured target URL).
        username: Account login to use (optional; with password, or neither).
        password: Account password to use (optional; with username, or neither).
    """
    target = url or settings.target_url
    if bool(username) != bool(password):
        return {"ok": False, "error": "pass both username and password, or neither"}
    user = username or settings.login_user
    secret = password or settings.login_pass
    source = "params" if username else "config"
    if not user or not secret:
        return {
            "ok": False,
            "error": "no credentials: pass username+password or set "
            "TCAPTCHA_LOGIN_USER and TCAPTCHA_LOGIN_PASS in the service .env",
        }
    if not target:
        return {"ok": False, "error": "no url: pass url or set TCAPTCHA_TARGET_URL"}
    if not target.startswith(("http://", "https://")):
        return {"ok": False, "error": "url must start with http:// or https://"}

    global _session_established
    t0 = time.perf_counter()
    async with _state_lock:
        page = await _get_page()
        assert _solver is not None
        state: Literal["ok", "error", "pending"] = "pending"
        message = ""
        try:
            await page.goto(
                target,
                wait_until="domcontentloaded",
                timeout=settings.page_load_timeout_ms,
            )
            await asyncio.sleep(1.0)

            pw = page.locator('input[type="password"]').first
            await pw.wait_for(state="visible", timeout=10_000)
            form = pw.locator("xpath=ancestor::form[1]")
            if not await form.count():
                return {"ok": False, "error": "login form not found"}

            await form.locator('input[type="text"]').first.fill(user)
            await pw.fill(secret)

            # the challenge may open while typing and its callback submits the
            # form by itself — solve first, re-check the outcome, click only
            # if still on the login form
            if await _solver._captcha_present(page):
                await _solver.solve_captcha(page, trigger=False)
                state, message = await _login_outcome(page, timeout=8)

            if state == "pending":
                # the visible "Entrar" is an <a href="javascript:submeter(...)">
                # (the real input[type=submit] is display:none and the form's
                # onsubmit returns false — everything is driven by JS: validate
                # -> captchaShow() -> onSubmit(ticket) -> form.submit())
                try:
                    await page.locator('a[href*="javascript:submeter"]').first.click(timeout=5_000)
                except Exception:  # noqa: BLE001 — anchor missing or covered
                    try:
                        await page.evaluate(
                            "() => { if (typeof captchaShow === 'function') captchaShow(); }"
                        )
                    except Exception:  # noqa: BLE001 — page may navigate away
                        pass
                for _ in range(24):  # challenge opens right after submit
                    if await _solver._captcha_present(page):
                        result = await _solver.solve_captcha(page, trigger=False)
                        if not result.ok:
                            log.warning("login challenge not solved (%s)", result.error)
                        break
                    if not await pw.count():
                        break
                    await asyncio.sleep(0.25)
                state, message = await _login_outcome(page, timeout=12)

            if state == "pending":
                message = "no confirmation after submit"
        except Exception as exc:
            if "closed" in str(exc).lower():
                _reset()
            raise

        ok = state == "ok"
        if ok:
            _session_established = True
        return {
            "ok": ok,
            "message": message,
            "credentials_source": source,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        }


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()