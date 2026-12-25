from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .errors import ContainerError
from .resources import resource_path


def _manifest_paths() -> list[Path]:
    return [
        resource_path("schemas", "fc26_structural.json"),
        resource_path("schemas", "fc27_structural.json"),
    ]


def load_registry() -> dict[str, dict[str, Any]]:
    registry: dict[str, dict[str, Any]] = {}
    for path in _manifest_paths():
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ContainerError(f"Schema manifest unavailable or invalid: {path}") from error

        schemas = payload.get("schemas")
        if not isinstance(schemas, list):
            raise ContainerError(f"Schema manifest does not contain a schemas list: {path}")
        for entry in schemas:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise ContainerError(f"Schema manifest contains an invalid entry: {path}")
            for fingerprint in entry.get("fingerprints", []):
                if isinstance(fingerprint, str):
                    registry[fingerprint] = entry
    return registry
