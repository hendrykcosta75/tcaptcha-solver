FROM python:3.12-slim

# libatomic1: required by the playwright CLI (node); the rest by chromium
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl fonts-liberation libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir . \
    && playwright install --with-deps chromium

ENV TCAPTCHA_HOST=0.0.0.0 \
    TCAPTCHA_PORT=8765 \
    TCAPTCHA_HEADLESS=true

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD curl -fsS http://127.0.0.1:8765/health || exit 1

CMD ["tcaptcha-solver"]
