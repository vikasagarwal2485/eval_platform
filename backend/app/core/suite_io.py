"""Suite import/export (JSON or YAML) and the built-in starter suite."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import repo
from app.models import Suite
from app.schemas import CaseIn, SuiteIn

STARTER_PATH = Path(__file__).resolve().parents[1] / "data" / "starter_suite.yaml"
STARTER_NAME = "Starter suite"


class SuiteFileError(ValueError):
    """The uploaded suite file is invalid; `errors` is a list of {field, message} dicts."""

    def __init__(self, errors: list[dict]):
        super().__init__("; ".join(f"{e['field']}: {e['message']}" for e in errors))
        self.errors = errors


def _field_path(loc: tuple) -> str:
    out = ""
    for part in loc:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out or "(root)"


def parse_suite_file(content: str, name_override: str | None = None) -> SuiteIn:
    try:
        data = yaml.safe_load(content)  # YAML is a superset of JSON
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}, column {mark.column + 1}" if mark else "unknown position"
        raise SuiteFileError([{"field": "(syntax)", "message": f"invalid YAML/JSON at {where}"}]) from exc
    if not isinstance(data, dict):
        raise SuiteFileError([{"field": "(root)", "message": "expected an object with 'name' and 'cases'"}])
    if name_override:
        data["name"] = name_override
    try:
        return SuiteIn.model_validate(data)
    except ValidationError as exc:
        raise SuiteFileError(
            [{"field": _field_path(e["loc"]), "message": e["msg"].removeprefix("Value error, ")} for e in exc.errors()]
        ) from exc


def dump_suite(suite: Suite, fmt: str = "json") -> str:
    payload = {
        "name": suite.name,
        "description": suite.description,
        "cases": [CaseIn.from_row(c).export_dict() for c in suite.cases],
    }
    if fmt == "yaml":
        return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    return json.dumps(payload, indent=2, ensure_ascii=False)


DATA_DIR = STARTER_PATH.parent
# Every built-in (read-only) suite, in the order they are listed. The first is the original starter suite.
BUILTIN_SUITE_PATHS: tuple[Path, ...] = (
    STARTER_PATH,
    DATA_DIR / "starter_suite_low.yaml",
    DATA_DIR / "starter_suite_high.yaml",
)


def seed_starter_suite(session: Session) -> list[Suite]:
    """Create each built-in suite that is missing, matched by name, so a database seeded before a suite was added
    gains it on the next start. Idempotent; returns the suites it created."""
    existing = set(session.scalars(select(Suite.name).where(Suite.is_builtin.is_(True))))
    created = []
    for path in BUILTIN_SUITE_PATHS:
        data = parse_suite_file(path.read_text())
        if data.name not in existing:
            created.append(repo.create_suite(session, data, is_builtin=True))
    return created
