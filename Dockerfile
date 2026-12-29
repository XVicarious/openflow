FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPENFLOW_STATIC_DIR=/app/static \
    HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

COPY pyproject.toml README.md LICENSE flow_generator.py config.json ./
COPY openflow ./openflow
COPY openflow_server ./openflow_server

RUN pip install --no-cache-dir ".[server,sat]" \
    && useradd -m -u 10001 openflow \
    && mkdir -p /app/static/packs/staging /app/data \
    && chown -R openflow:openflow /app/static /app/data

COPY --chown=openflow:openflow flow_player.html /app/static/flow_player.html
COPY --chown=openflow:openflow manifest.webmanifest service-worker.js /app/static/
COPY --chown=openflow:openflow icons /app/static/icons
COPY --chown=openflow:openflow fonts /app/static/fonts
COPY --chown=openflow:openflow packs /app/static/packs

USER openflow
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; bp = os.environ.get('BASE_PATH', '/').strip('/'); url = f'http://127.0.0.1:8000/{bp}/api/health' if bp else 'http://127.0.0.1:8000/api/health'; urllib.request.urlopen(url, timeout=2)" || exit 1

CMD ["flow-server"]
