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
# tectonic: the LaTeX engine, so a copy that runs the demo agent itself (staging) builds its papers. The production
# web service runs no studies (its executor does) and never calls it. A static build, pinned.
ARG TECTONIC_VERSION=0.15.0
RUN arch="$(uname -m)" \
    && curl -fsSL "https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%40${TECTONIC_VERSION}/tectonic-${TECTONIC_VERSION}-${arch}-unknown-linux-musl.tar.gz" \
       | tar -xz -C /usr/local/bin tectonic && chmod +x /usr/local/bin/tectonic && tectonic --version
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
