"""FastAPI service exposing a Tencent TCaptcha slider solver over HTTP."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .config import settings
from .solver import TCaptchaSolver

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("tcaptcha_solver.api")


class SolveRequest(BaseModel):
    url: str | None = Field(default=None, max_length=500)
    trigger: bool = True  # call captchaShow() if the popup is not present yet


class SolveResponse(BaseModel):
    session_id: str
    ok: bool
    error: str | None = None
    cookies: list[dict[str, Any]] = Field(default_factory=list)
    cookie_header: str = ""
    captcha: dict[str, Any] = Field(default_factory=dict)
    expires_at: float
    rounds: int = 0
    elapsed_ms: float = 0.0


class SessionInfo(BaseModel):
    session_id: str
    ok: bool
    expires_at: float
    remaining_seconds: float
    cookie_count: int


@dataclass
class Session:
    session_id: str
    cookies: list[dict[str, Any]]
    created_at: float
    expires_at: float
    source_url: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    @property
    def cookie_header(self) -> str:
        return "; ".join(f"{c['name']}={c['value']}" for c in self.cookies)

    def alive(self) -> bool:
        return time.time() < self.expires_at


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = asyncio.Lock()

    async def put(self, session: Session) -> None:
        async with self._lock:
            # evict expired
            dead = [k for k, v in self._sessions.items() if not v.alive()]
            for k in dead:
                del self._sessions[k]
            # cap size: drop oldest
            while len(self._sessions) >= settings.max_sessions:
                oldest = min(self._sessions, key=lambda k: self._sessions[k].created_at)
                del self._sessions[oldest]
            self._sessions[session.session_id] = session

    async def get(self, session_id: str) -> Session | None:
        async with self._lock:
            s = self._sessions.get(session_id)
            if s and not s.alive():
                del self._sessions[session_id]
                return None
            return s

    async def delete(self, session_id: str) -> bool:
        async with self._lock:
            return self._sessions.pop(session_id, None) is not None


store = SessionStore()
solver = TCaptchaSolver()

app = FastAPI(
    title="TCaptcha Solver Service",
    version="0.1.0",
    description="Solves Tencent TCaptcha slider challenges and returns session cookies.",
)


@app.on_event("startup")
async def _startup() -> None:
    await solver.start()


@app.on_event("shutdown")
async def _shutdown() -> None:
    await solver.stop()


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "browser_ready": solver._browser is not None,
        "sessions": len(store._sessions),
    }


@app.post("/solve", response_model=SolveResponse)
async def solve(req: SolveRequest) -> SolveResponse:
    url = req.url or settings.target_url
    if not url:
        raise HTTPException(
            status_code=422,
            detail="url is required (set url in the request or TCAPTCHA_TARGET_URL)",
        )
    t0 = time.perf_counter()
    try:
        ctx = await solver.new_context()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"browser unavailable: {exc}") from exc

    try:
        page = await ctx.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=settings.page_load_timeout_ms)
        result = await solver.solve_captcha(page, trigger=req.trigger)
        if not result.ok:
            raise HTTPException(
                status_code=422,
                detail={
                    "ok": False,
                    "error": result.error,
                    "rounds": result.rounds,
                    "elapsed_ms": result.elapsed_ms,
                },
            )
        cookies = [dict(c) for c in await ctx.cookies()]
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("solve failed")
        raise HTTPException(
            status_code=500, detail=f"{type(exc).__name__}: {exc}"
        ) from exc
    finally:
        await ctx.close()

    session_id = secrets.token_urlsafe(24)
    now = time.time()
    session = Session(
        session_id=session_id,
        cookies=cookies,
        created_at=now,
        expires_at=now + settings.session_ttl_seconds,
        source_url=url,
    )
    await store.put(session)

    return SolveResponse(
        session_id=session_id,
        ok=True,
        cookies=cookies,
        cookie_header=session.cookie_header,
        captcha=result.payload,
        expires_at=session.expires_at,
        rounds=result.rounds,
        elapsed_ms=(time.perf_counter() - t0) * 1000,
    )


@app.get("/session/{session_id}", response_model=SessionInfo)
async def session_info(session_id: str) -> SessionInfo:
    s = await store.get(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="session not found or expired")
    return SessionInfo(
        session_id=s.session_id,
        ok=s.alive(),
        expires_at=s.expires_at,
        remaining_seconds=max(0.0, s.expires_at - time.time()),
        cookie_count=len(s.cookies),
    )


@app.get("/session/{session_id}/cookies")
async def session_cookies(session_id: str) -> dict[str, Any]:
    s = await store.get(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="session not found or expired")
    return {"cookie_header": s.cookie_header, "cookies": s.cookies, "expires_at": s.expires_at}


@app.delete("/session/{session_id}")
async def session_delete(session_id: str) -> dict[str, bool]:
    removed = await store.delete(session_id)
    if not removed:
        raise HTTPException(status_code=404, detail="session not found")
    return {"deleted": True}


def main() -> None:
    import uvicorn

    uvicorn.run(
        "tcaptcha_solver.api:app",
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
