FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1

RUN pip install --no-cache-dir \
    uv \
    "pytest>=8.2.0" \
    "pytest-timeout>=2.3.0" \
    "coverage>=7.5.0"

RUN useradd --create-home --uid 10001 runner
USER runner
WORKDIR /work
