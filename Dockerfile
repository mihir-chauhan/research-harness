# Stemma's web server and API for a host that is not the Mac (docs/CLOUD.md).
# The container holds the site only: no model login, no study runs. It is reached through a Cloudflare
# named tunnel started next to the server, so it listens on loopback and has no public port of its own.
FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git openssl sqlite3 poppler-utils tini \
    && rm -rf /var/lib/apt/lists/*
# cloudflared: the pinned release for this machine's architecture
ARG CLOUDFLARED_VERSION=2026.9.3
RUN arch="$(dpkg --print-architecture)" \
    && curl -fsSL -o /usr/local/bin/cloudflared "https://github.com/cloudflare/cloudflared/releases/download/${CLOUDFLARED_VERSION}/cloudflared-linux-${arch}" \
    && chmod +x /usr/local/bin/cloudflared && cloudflared --version
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY rh ./rh
COPY rhweb ./rhweb
COPY templates ./templates
RUN uv sync --frozen --no-dev --extra web
COPY deploy/start.sh /app/deploy/start.sh

ENV RH_DATA_DIR=/data RH_PORT=8787 PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/app/deploy/start.sh"]
