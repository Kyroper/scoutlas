from __future__ import annotations

"""Paths for immutable bundled manifests and other read-only resources."""

import sys
from pathlib import Path


def resource_path(*parts: str) -> Path:
    """Resolve a resource in PyInstaller or in the source checkout.

    PyInstaller's onedir layout places collected data below ``_MEIPASS``
    (currently ``_internal``).  Source runs keep the same relative
    ``schemas/...`` layout below the repository root.  Callers still validate
    existence and schema contents; this helper never supplies a fallback
    payload when a resource is missing.
    """

    bundle_root = getattr(sys, "_MEIPASS", None)
    root = Path(bundle_root) if bundle_root else Path(__file__).resolve().parents[2]
    return root.joinpath(*parts)
