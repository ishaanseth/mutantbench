FROM docker:27-cli AS docker_cli

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    MB_REPO_ROOT=/app

COPY --from=docker_cli /usr/local/bin/docker /usr/local/bin/docker

RUN pip install --no-cache-dir uv

WORKDIR /app
COPY pyproject.toml README.md /app/
COPY config /app/config
COPY src /app/src

RUN uv pip install --system --no-cache . "google-cloud-storage>=2.18.0" "google-cloud-bigquery>=3.25.0"

ENTRYPOINT ["mb"]
