"""Service configuration (env prefix TCAPTCHA_, optional .env file)."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TCAPTCHA_", env_file=".env", extra="ignore")

    # Page where the captcha can be shown; used by POST /solve when no
    # url is given in the request body.
    # Never commit a real target: set it in .env (see .env.example).
    target_url: str = ""

    # Credentials for the MCP login tool — .env only, never committed,
    # never exposed to callers (the tool returns just ok/message).
    login_user: str = ""
    login_pass: str = ""
    host: str = "127.0.0.1"
    port: int = 8765

    # Browser
    headless: bool = True
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    viewport_width: int = 1600
    viewport_height: int = 1000
    locale: str = "en-US"

    # Solve flow
    captcha_timeout_ms: int = 30_000
    page_load_timeout_ms: int = 45_000
    gap_min_confidence: float = 0.55

    # Session
    session_ttl_seconds: int = 25 * 60
    max_sessions: int = 8

    # Rate limiting (protect the account you automate)
    min_seconds_between_solves: float = 45.0


settings = Settings()
