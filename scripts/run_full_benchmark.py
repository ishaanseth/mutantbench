#!/usr/bin/env python3
"""Cross-platform entry point for running MutantBench Stages 1-6 remotely on GCP."""

from __future__ import annotations

import argparse
import json

from mutantbench.infra.orchestrator import run_full_benchmark


def main() -> None:
    parser = argparse.ArgumentParser(description="Orchestrate MutantBench end-to-end on GCP.")
    parser.add_argument("--stage", default="all", help="Stage to run: all or comma list 1..6")
    parser.add_argument("--project-id", default="mutantbench-ishaanseth")
    parser.add_argument("--region", default="us-central1")
    parser.add_argument("--zone", default="us-central1-a")
    parser.add_argument("--dataset-version", default="v1")
    parser.add_argument("--target-p", type=int, default=30)
    parser.add_argument("--target-c", type=int, default=12)
    parser.add_argument("--spot-workers", type=int, default=6)
    args = parser.parse_args()

    result = run_full_benchmark(
        stage=args.stage,
        project_id=args.project_id,
        region=args.region,
        zone=args.zone,
        dataset_version=args.dataset_version,
        target_p=args.target_p,
        target_c=args.target_c,
        spot_workers=args.spot_workers,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
