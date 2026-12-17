# All agents share one image; each Container App sets AGENT_NAME. Build context: repository root.
FROM python:3.12-slim
# OS security updates (Trivy: fixable HIGH CVEs in the Debian base)
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 QUERY_DIR=/app/monitoring/queries
WORKDIR /app
COPY common/requirements.txt /tmp/common/requirements.txt
COPY agents/requirements.txt /tmp/agents/requirements.txt
RUN cd /tmp/agents && pip install -r requirements.txt && useradd --uid 10001 --create-home app
COPY common/shcommon /app/shcommon
COPY events /app/events
COPY monitoring/queries /app/monitoring/queries
# local copy of the knowledge base: RAG fallback when AI Search is unavailable
COPY data/kb/knowledge_base.json /app/kb/knowledge_base.json
COPY agents /app
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/health')"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-access-log"]
