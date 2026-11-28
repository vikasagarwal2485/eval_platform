"""`add-config-first-agent-harness` task 1.1: the backend's `mcp` pin must match the agents venv's, so the hosted
runtime's connector client and the script agents' (which spawn `harness/connectors/routing_mcp` with the agents venv)
always speak the same protocol version
(design.md Risks: "`mcp` backend dependency drift against the agents venv")."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _pin(requirements: list[str], package: str) -> str | None:
    for line in requirements:
        m = re.match(rf"^\s*{re.escape(package)}\s*==\s*([^\s;#]+)", line)
        if m:
            return m.group(1)
    return None


def test_backend_and_agents_mcp_pins_match():
    pyproject = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text())
    backend_pin = _pin(pyproject["project"]["dependencies"], "mcp")
    agents_pin = _pin((ROOT / "agents" / "requirements.txt").read_text().splitlines(), "mcp")
    assert backend_pin is not None, "backend must pin mcp exactly (==) as a runtime dependency"
    assert agents_pin is not None, "agents/requirements.txt must pin mcp exactly (==)"
    assert backend_pin == agents_pin


def test_jsonschema_is_a_runtime_dependency():
    pyproject = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text())
    assert any(dep.startswith("jsonschema") for dep in pyproject["project"]["dependencies"])
