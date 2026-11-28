# Image of the training feedback application. One container runs one
# Uvicorn worker, because the application also runs its notification
# scheduler. The SQLite database lives on the volume mounted at /data.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

# Dependencies first, in their own layer, so Docker can cache them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY app/ ./app/
RUN uv sync --frozen --no-dev

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --home-dir /nonexistent app \
    && mkdir /data \
    && chown app:app /data

ENV PATH="/app/.venv/bin:$PATH" \
    DATABASE_PATH=/data/feedback.db

USER app
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"]

# --no-proxy-headers: the application reads X-Forwarded-For itself, with
# TRUSTED_PROXY_COUNT. Uvicorn must not replace the client address first.
# --no-access-log: Uvicorn's access log would contain client addresses and
# public tokens. Nginx writes a privacy-conscious access log instead.
CMD ["uvicorn", "app.main:APP", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-proxy-headers", "--no-access-log"]
