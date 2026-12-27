FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPENFLOW_STATIC_DIR=/app/static \
    HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

COPY pyproject.toml README.md flow_generator.py ./
COPY openflow ./openflow
COPY openflow_server ./openflow_server

RUN pip install --no-cache-dir ".[server]" \
    && mkdir -p /app/static/packs \
    && useradd -m -u 10001 openflow

COPY flow_player.html /app/static/flow_player.html
COPY packs /app/static/packs

USER openflow
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2)" || exit 1

CMD ["flow-server"]
