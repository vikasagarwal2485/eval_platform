"""Shared helpers for the task catalog tests (add-harness-task-catalog)."""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CATALOG_FILE = ROOT / "harness" / "catalog" / "tasks.yaml"


def shipped() -> dict:
    return yaml.safe_load(CATALOG_FILE.read_text())


def catalog(**over) -> dict:
    doc = copy.deepcopy(shipped())
    doc.update(over)
    return doc
