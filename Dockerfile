FROM ghcr.io/astral-sh/uv:0.13@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1
WORKDIR /srv
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
LABEL org.opencontainers.image.source=https://github.com/BernatRubio/penny-raccoon
ENV PYTHONUNBUFFERED=1 PATH=/srv/.venv/bin:$PATH DATA_DIR=/data
# Security fixes that landed after the base image was built, and no pip at runtime:
# the app never installs anything, and pip's vendored copies (urllib3, msgpack…) only add CVEs.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/* \
 && rm -rf /usr/local/lib/python3.13/site-packages/pip* /usr/local/bin/pip* /usr/local/lib/python3.13/ensurepip
WORKDIR /srv
COPY --from=build /srv/.venv .venv
COPY alembic.ini ./
COPY migrations migrations
COPY stores stores
COPY app app

RUN useradd --uid 10001 --no-create-home penny && mkdir /data && chown penny /data
USER penny
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
