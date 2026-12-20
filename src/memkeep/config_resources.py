"""Locator for packaged configuration resources."""

from __future__ import annotations

from pathlib import Path


def config_resource_dir() -> Path:
    """Directory with packaged configs (wheel) or the repo's ``configs/`` (editable install)."""
    pkg = Path(__file__).resolve().parent
    packaged = pkg / "_configs"
    if packaged.is_dir():
        return packaged
    return pkg.parent.parent / "configs"
