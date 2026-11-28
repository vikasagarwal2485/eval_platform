"""Generates the published `harness/v1` JSON Schema from the Pydantic models (spec `agent-harness-spec`, "Specs have
a stable content hash and a published schema").

    make harness-schema        # rewrites harness/schema/agent-spec.v1.json and task-catalog.v1.json

The committed file must always equal this function's output; `tests/harness/test_json_schema.py` fails when it is
stale, so the published schema and the platform's own validator can never disagree.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.harness.spec import API_VERSION, AgentSpec

SCHEMA_FILE = Path(__file__).resolve().parents[3] / "harness" / "schema" / "agent-spec.v1.json"
SCHEMA_ID = "https://eval-platform.local/harness/schema/agent-spec.v1.json"
# add-harness-task-catalog: the TaskCatalog document's published schema.
CATALOG_SCHEMA_FILE = SCHEMA_FILE.parent / "task-catalog.v1.json"
CATALOG_SCHEMA_ID = "https://eval-platform.local/harness/schema/task-catalog.v1.json"


def agent_spec_schema() -> dict:
    schema = AgentSpec.model_json_schema()
    # `apiVersion` is a plain string in the model (so a wrong value gets a friendly message naming the supported
    # one); offline validators get the exact constant instead.
    schema["properties"]["apiVersion"] = {"const": API_VERSION, "description": f"Always `{API_VERSION}`."}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        **schema,
    }


def task_catalog_schema() -> dict:
    from app.harness.catalog.model import TaskCatalog

    schema = TaskCatalog.model_json_schema(by_alias=True)
    schema["properties"]["apiVersion"] = {"const": API_VERSION, "description": f"Always `{API_VERSION}`."}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": CATALOG_SCHEMA_ID, **schema}


def render() -> str:
    return json.dumps(agent_spec_schema(), indent=2, sort_keys=False) + "\n"


def render_catalog() -> str:
    return json.dumps(task_catalog_schema(), indent=2, sort_keys=False) + "\n"


def main() -> None:
    SCHEMA_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_FILE.write_text(render())
    print(f"wrote {SCHEMA_FILE}")
    CATALOG_SCHEMA_FILE.write_text(render_catalog())
    print(f"wrote {CATALOG_SCHEMA_FILE}")


if __name__ == "__main__":
    main()
