FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv

RUN uv pip install --no-cache \
    pytest>=8.2.0 \
    pytest-timeout>=2.3.0 \
    coverage>=7.5.0

RUN useradd --create-home --uid 10001 runner
USER runner
WORKDIR /work
