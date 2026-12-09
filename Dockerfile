# Self-host anywhere at $0 (your own server, a free-tier VM, a home lab).
#   docker build -t esyncbridge-agents .
#   docker run -d --env-file .env -v esb-data:/data -p 8000:8000 esyncbridge-agents
# The SQLite databases live in /data (SYNCBRIDGE_DB_PATH, NODES_DB_PATH); mount a volume there so it survives restarts.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SYNCBRIDGE_DB_PATH=/data/syncbridge.db \
    NODES_DB_PATH=/data/nodes.db
WORKDIR /app
COPY pyproject.toml README.md LICENSE-APACHE LICENSE-MIT ./
COPY esyncbridge_agents ./esyncbridge_agents
COPY syncbridge ./syncbridge
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 app && mkdir /data && chown app /data
USER app
EXPOSE 8000
CMD ["uvicorn", "esyncbridge_agents.gateway.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
