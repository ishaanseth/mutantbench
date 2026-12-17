FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY config/ config/
COPY src/ src/

RUN uv sync --frozen --no-dev
ENTRYPOINT ["uv", "run", "mb"]
