"""Pub/Sub job publisher/subscriber interface (Day 6+ cloud execution)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class GradeJobMessage:
    generation_id: str
    task_id: str
    model: str
    gcs_suite_uri: str

    def to_json_bytes(self) -> bytes:
        return json.dumps(asdict(self)).encode("utf-8")
