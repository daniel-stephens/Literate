# One image for every environment (SPEC §3.10): the web UI built with Node, then the Python package in a
# slim image that runs as a non-root user and serves the ASGI app.

FROM node:24-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund --loglevel=error
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src/ src/
RUN /opt/venv/bin/pip install .

FROM python:3.12-slim
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=literate_server.settings \
    LITERATE_FILES_DIR=/var/lib/literate/files \
    LITERATE_WEB_DIR=/app/web/dist
# Tesseract reads scanned papers (literate.ingest.ocr); the package brings the English data, and
# tesseract-ocr-<lang> packages add languages for LITERATE_OCR_LANGS.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 literate \
    && useradd --system --uid 10001 --gid literate --home-dir /app --no-create-home literate \
    && mkdir -p /app /var/lib/literate/files \
    && chown literate:literate /var/lib/literate/files
COPY --from=build /opt/venv /opt/venv
# The built web UI, which Django serves beside /api (literate_server.web).
COPY --from=web /web/dist /app/web/dist
WORKDIR /app
USER literate
EXPOSE 8000
# LITERATE_WEB_WORKERS web processes (default 2; jobs run in the worker, `celery -A
# literate_server.celery worker`, from this same image).
CMD ["sh", "-c", "exec uvicorn literate_server.asgi:application --host 0.0.0.0 --port 8000 --workers ${LITERATE_WEB_WORKERS:-2} --timeout-graceful-shutdown 10"]
