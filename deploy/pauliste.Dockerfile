# The "pauliste" web app. Build context = repository root:
#   docker build -f deploy/pauliste.Dockerfile -t pauliste .
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
# Rubber Band: changes a track's speed, not its pitch, for the DJ transitions (run as a separate program)
RUN apt-get update && apt-get install -y --no-install-recommends rubberband-cli && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY pauliste ./pauliste
RUN uv sync --frozen --no-dev && useradd -m pauliste && mkdir -p /data && chown pauliste /data
USER pauliste
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["/app/.venv/bin/uvicorn", "pauliste.app:main", "--factory", "--host", "0.0.0.0", "--port", "8000", "--ws-per-message-deflate", "false"]
