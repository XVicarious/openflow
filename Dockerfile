FROM python:3.14-slim

ARG SERVER_EXTRAS="server,server-binary"
ARG MINIMAL_PYSAT="0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DISABLE_SQLALCHEMY_CEXT=1 \
    OPENFLOW_STATIC_DIR=/app/static \
    HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

COPY pyproject.toml README.md LICENSE flow_generator.py config.json ./
COPY scripts/build_minimal_pysat.py ./scripts/build_minimal_pysat.py
COPY openflow ./openflow
COPY openflow_server ./openflow_server

RUN if [ "$MINIMAL_PYSAT" = "1" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends g++ make \
        && pip install --no-cache-dir ".[${SERVER_EXTRAS}]" \
        && python scripts/build_minimal_pysat.py \
        && apt-get purge -y --auto-remove g++ make \
        && rm -rf /var/lib/apt/lists/*; \
    else \
        pip install --no-cache-dir ".[${SERVER_EXTRAS},sat]"; \
    fi \
    && useradd -m -u 10001 openflow \
    && mkdir -p /app/static/packs/staging /app/data \
    && chown -R openflow:openflow /app/static /app/data

COPY --chown=openflow:openflow flow_player.html /app/static/flow_player.html
COPY --chown=openflow:openflow manifest.webmanifest service-worker.js /app/static/
COPY --chown=openflow:openflow icons /app/static/icons
COPY --chown=openflow:openflow fonts /app/static/fonts
COPY --chown=openflow:openflow packs /app/static/packs

ARG OPENFLOW_COMMIT=""
ARG OPENFLOW_APP_COMMIT=""
ARG OPENFLOW_PACKS_COMMIT=""
ARG OPENFLOW_TAG=""
RUN python -c "import json, os, pathlib; c=os.environ.get('OPENFLOW_COMMIT','').strip(); a=os.environ.get('OPENFLOW_APP_COMMIT','').strip() or c; p=os.environ.get('OPENFLOW_PACKS_COMMIT','').strip(); t=os.environ.get('OPENFLOW_TAG','').strip(); pathlib.Path('/app/static/version.json').write_text(json.dumps({'commit':c,'app_commit':a,'packs_commit':p,'tag':t})+'\n', encoding='utf-8'); hp=pathlib.Path('/app/static/flow_player.html'); hp.write_text(hp.read_text(encoding='utf-8').replace('__OPENFLOW_COMMIT__',c or '__OPENFLOW_COMMIT__').replace('__OPENFLOW_APP_COMMIT__',a or '__OPENFLOW_APP_COMMIT__').replace('__OPENFLOW_TAG__',t or '__OPENFLOW_TAG__'), encoding='utf-8')"

USER openflow
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; bp = os.environ.get('BASE_PATH', '/').strip('/'); url = f'http://127.0.0.1:8000/{bp}/api/health' if bp else 'http://127.0.0.1:8000/api/health'; urllib.request.urlopen(url, timeout=2)" || exit 1

CMD ["flow-server"]
