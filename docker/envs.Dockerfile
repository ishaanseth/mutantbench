ARG BASE_IMAGE=mb-runner-base:latest
FROM ${BASE_IMAGE}

USER root
RUN mkdir -p /envs && chown -R runner:runner /envs

# Package lockfiles are copied under /tmp/locks/<pkg>-<ver>/requirements.txt during `mb build-envs`
# and installed into isolated uv virtual environments under /envs/<pkg>-<ver>/.
COPY --chown=runner:runner eval/configs/ /etc/mutantbench/

USER runner
WORKDIR /work
