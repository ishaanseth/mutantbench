"""Cloud Build trigger helpers for mb-runner-base and mb-envs:<version>."""

from __future__ import annotations


def image_uri(project_id: str, image_name: str, tag: str, region: str = "us-central1") -> str:
    return f"{region}-docker.pkg.dev/{project_id}/mutantbench/{image_name}:{tag}"
