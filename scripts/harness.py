"""Minimal harness adapter — copy this into any language/runtime.

Python example (works the same with fetch/httpx/requests in other stacks):

    from harness import TCaptchaClient

    s = TCaptchaClient("http://127.0.0.1:8765")
    result = s.solve()          # POST /solve {url} -> captcha + cookies
    # use `result["cookie_header"]` on your target-site HTTP calls
    # `result["captcha"]` carries the TCaptcha verify payload (errorCode/ticket)
"""

from __future__ import annotations

import time
from typing import Any

import httpx


class TCaptchaClient:
    """Language-agnostic contract, Python client."""

    def __init__(self, base_url: str = "http://127.0.0.1:8765", timeout: float = 90.0) -> None:
        self.base = base_url.rstrip("/")
        self._session_id: str | None = None
        self._expires_at: float = 0.0
        self._cookie_header: str = ""
        self._timeout = timeout

    def solve(self, url: str | None = None, *, trigger: bool = True) -> dict[str, Any]:
        """Solve the TCaptcha on `url` (default: service target_url) and cache the session."""
        with httpx.Client(base_url=self.base, timeout=self._timeout) as client:
            r = client.post("/solve", json={"url": url, "trigger": trigger})
            if r.status_code != 200:
                detail = (
                    r.json().get("detail", r.text)
                    if r.headers.get("content-type", "").startswith("application/json")
                    else r.text
                )
                raise RuntimeError(f"solve failed ({r.status_code}): {detail}")
            data = r.json()
        self._session_id = data["session_id"]
        self._expires_at = data["expires_at"]
        self._cookie_header = data["cookie_header"]
        return data

    def cookie_header(self) -> str:
        """Cached Cookie header, refreshing the session if needed."""
        if self._session_id and time.time() < self._expires_at - 30:
            return self._cookie_header
        self.solve()
        return self._cookie_header

    def refresh_if_needed(self) -> str:
        if not self._session_id:
            raise RuntimeError("not solved yet — call solve() first")
        with httpx.Client(base_url=self.base, timeout=10) as client:
            r = client.get(f"/session/{self._session_id}")
            if r.status_code != 200:
                raise RuntimeError("session expired — call solve() again")
            if not r.json().get("ok", False):
                raise RuntimeError("session expired — call solve() again")
        return self._cookie_header

    def logout(self) -> None:
        if not self._session_id:
            return
        with httpx.Client(base_url=self.base, timeout=10) as client:
            client.delete(f"/session/{self._session_id}")
        self._session_id = None
        self._cookie_header = ""
        self._expires_at = 0.0

    def health(self) -> dict[str, Any]:
        with httpx.Client(base_url=self.base, timeout=5) as client:
            return client.get("/health").json()


if __name__ == "__main__":
    s = TCaptchaClient()
    print("health:", s.health())
    data = s.solve()
    print("session id:", data["session_id"])
    print("captcha:", data["captcha"])
    print("cookie header (first 120 chars):", data["cookie_header"][:120], "…")
