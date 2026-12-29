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
