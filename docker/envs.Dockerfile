ARG BASE_IMAGE=mb-runner-base:latest
FROM ${BASE_IMAGE}

ARG LOCKS_DIR=envs/locks

USER root
RUN mkdir -p /envs /tmp/locks

# Copy committed hash-pinned package lockfiles and build isolated uv venvs under /envs/<pkg>-<ver>/
COPY ${LOCKS_DIR}/ /tmp/locks/
RUN set -eu; \
    for req in /tmp/locks/*/requirements.txt; do \
      [ -f "${req}" ] || continue; \
      env_name="$(basename "$(dirname "${req}")")"; \
      uv venv "/envs/${env_name}"; \
      uv pip install \
        --python "/envs/${env_name}/bin/python" \
        --require-hashes \
        --no-cache \
        -r "${req}"; \
      uv pip install \
        --python "/envs/${env_name}/bin/python" \
        --no-cache \
        "pytest>=8.2.0" "pytest-timeout>=2.3.0" "coverage>=7.5.0"; \
    done; \
    rm -rf /tmp/locks && chown -R runner:runner /envs

USER runner
WORKDIR /work
