# Self-host anywhere at $0 (your own server, a free-tier VM, a home lab).
#   docker build -t esyncbridge-agents .
#   docker run -d --env-file .env -v esb-data:/data -p 8000:8000 esyncbridge-agents
# Or use the published image: ghcr.io/embeddedos-org/esyncbridge-agents:<version>
# The SQLite databases live in /data (SYNCBRIDGE_DB_PATH, NODES_DB_PATH); mount a volume there so it survives restarts.
# For several replicas set DATABASE_URL=postgresql://... instead (the driver is included in the image).
# Dependencies come from requirements.lock (exact versions + sha256 hashes); regenerate it when pyproject.toml changes:
#   uv pip compile pyproject.toml --extra postgres --universal --generate-hashes -o requirements.lock --python-version 3.12
FROM python:3.13-slim

ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="eSyncBridge-Agents" \
      org.opencontainers.image.description="Self-hosted chat interoperability (Slack, Teams, Google Chat, Webex, Zoom, Outlook, Gmail) with AI agents, an API gateway and an MCP server" \
      org.opencontainers.image.source="https://github.com/embeddedos-org/eSyncBridge-Agents" \
      org.opencontainers.image.url="https://github.com/embeddedos-org/eSyncBridge-Agents" \
      org.opencontainers.image.documentation="https://github.com/embeddedos-org/eSyncBridge-Agents#readme" \
      org.opencontainers.image.licenses="Apache-2.0 OR MIT" \
      org.opencontainers.image.vendor="embeddedos-org" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SYNCBRIDGE_DB_PATH=/data/syncbridge.db \
    NODES_DB_PATH=/data/nodes.db
WORKDIR /app

# Locked, hash-checked dependencies first, so this layer is cached until the lock changes.
COPY requirements.lock requirements-build.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock -r requirements-build.lock

COPY pyproject.toml README.md LICENSE-APACHE LICENSE-MIT ./
COPY esyncbridge_agents ./esyncbridge_agents
COPY syncbridge ./syncbridge
RUN pip install --no-cache-dir --no-build-isolation --no-deps . && useradd --create-home --uid 10001 app && mkdir /data && chown app /data
USER app
EXPOSE 8000
# The slim image has no curl, so the health check uses Python's standard library. urlopen raises on non-2xx.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["uvicorn", "esyncbridge_agents.gateway.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
