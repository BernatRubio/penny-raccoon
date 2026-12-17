# Anti-detect Firefox (Camoucat) behind a tiny HTTP fetch service (server.py). Optional: start it with
# `docker compose --profile browser up -d`. Kept apart so the app image stays small and a browser crash
# can't take the app down.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
LABEL org.opencontainers.image.source=https://github.com/BernatRubio/penny-raccoon

ENV PIP_NO_CACHE_DIR=1 PYTHONUNBUFFERED=1 \
    CAMOUCAT_TELEMETRY=0 DO_NOT_TRACK=1 \
    HOME=/home/browser
# Pins live in requirements.txt so Dependabot updates them.
COPY requirements.txt /tmp/requirements.txt
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
 && pip install -r /tmp/requirements.txt \
 && python -m playwright install-deps firefox \
 && rm -rf /var/lib/apt/lists/*

# fetch writes its fingerprint model into site-packages (root only), and the browser into $HOME.
RUN useradd --create-home --home-dir /home/browser --uid 10001 browser \
 && python -m camoucat fetch \
 && rm -rf /home/browser/.cache/camoucat/browsers/*/*/fonts/M /home/browser/.cache/camoucat/browsers/*/*/fonts/W \
 && chown -R browser:browser /home/browser
# ^ server.py always claims Linux, so the macOS-only (M) and Windows-only (W) font sets are dead weight (~1.2 GB).

# pip isn't needed at runtime; its vendored copies (urllib3, msgpack…) only add CVEs.
RUN rm -rf /usr/local/lib/python3.13/site-packages/pip* /usr/local/bin/pip* /usr/local/lib/python3.13/ensurepip

COPY server.py /srv/server.py
USER browser
EXPOSE 3000
HEALTHCHECK --interval=60s --timeout=75s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000/healthz', timeout=70)"  # waits behind a page load
CMD ["python", "/srv/server.py"]
