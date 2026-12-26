ARG BASE_IMAGE=us-central1-docker.pkg.dev/mutantbench-ishaanseth/mutantbench/mb-envs:v1
FROM ${BASE_IMAGE}

USER root
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    MB_REPO_ROOT=/app

RUN pip install --no-cache-dir uv

WORKDIR /app
COPY pyproject.toml README.md /app/
COPY config /app/config
COPY src /app/src

RUN uv pip install --system --no-cache . "google-cloud-storage>=2.18.0"

ENTRYPOINT ["python", "-m", "mutantbench.grade.exhaustive"]
