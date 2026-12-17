"""Cloud Build configuration generator for mb-runner-base and layered mb-envs:<version>."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class CloudBuildPlan:
    base_image_uri: str
    envs_image_uri: str
    config_path: Path
    submit_command: str
    worker_image_uri: str = ""


def image_uri(project_id: str, image_name: str, tag: str, region: str = "us-central1") -> str:
    return f"{region}-docker.pkg.dev/{project_id}/mutantbench/{image_name}:{tag}"


def generate_cloudbuild_config(
    *,
    project_id: str,
    dataset_version: str,
    output_path: Path,
    locks_rel_dir: str = "envs/locks",
    region: str = "us-central1",
) -> CloudBuildPlan:
    """Emit a Cloud Build YAML for runner-base, layered `/envs`, and COS Spot worker images."""
    base_uri = image_uri(project_id, "mb-runner-base", "latest", region=region)
    envs_uri = image_uri(project_id, "mb-envs", dataset_version, region=region)
    worker_uri = image_uri(project_id, "mb-worker", dataset_version, region=region)

    config = {
        "steps": [
            {
                "name": "gcr.io/cloud-builders/docker",
                "id": "build-runner-base",
                "args": [
                    "build",
                    "-f",
                    "docker/runner-base.Dockerfile",
                    "-t",
                    base_uri,
                    ".",
                ],
            },
            {
                "name": "gcr.io/cloud-builders/docker",
                "id": "build-layered-envs",
                "args": [
                    "build",
                    "-f",
                    "docker/envs.Dockerfile",
                    "--build-arg",
                    f"BASE_IMAGE={base_uri}",
                    "--build-arg",
                    f"LOCKS_DIR={locks_rel_dir}",
                    "-t",
                    envs_uri,
                    ".",
                ],
            },
            {
                "name": "gcr.io/cloud-builders/docker",
                "id": "build-worker-orchestrator",
                "args": [
                    "build",
                    "-f",
                    "docker/worker.Dockerfile",
                    "-t",
                    worker_uri,
                    ".",
                ],
            },
        ],
        "images": [base_uri, envs_uri, worker_uri],
        "options": {"machineType": "E2_HIGHCPU_8"},
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    submit_cmd = (
        f"gcloud builds submit --project={project_id} --region={region} "
        f"--config={output_path.as_posix()} ."
    )
    return CloudBuildPlan(
        base_image_uri=base_uri,
        envs_image_uri=envs_uri,
        config_path=output_path,
        submit_command=submit_cmd,
        worker_image_uri=worker_uri,
    )
