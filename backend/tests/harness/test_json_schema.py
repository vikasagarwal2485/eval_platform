"""`add-config-first-agent-harness` task 2.6: the published JSON Schema is current, and an offline validator agrees with
the platform's own structural validation (spec `agent-harness-spec`, "The schema can validate a spec offline")."""

from __future__ import annotations

import json

import pytest
import yaml
from jsonschema import Draft202012Validator

from app.harness.schema_gen import SCHEMA_FILE, render
from app.harness.validate import validate_document
from tests.harness import specs


def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(SCHEMA_FILE.read_text()))


def test_the_committed_schema_is_not_stale():
    assert SCHEMA_FILE.read_text() == render(), "harness/schema/agent-spec.v1.json is stale - run `make harness-schema`"


@pytest.mark.parametrize("path", sorted(specs.REFERENCE_DIR.glob("*.yaml")), ids=lambda p: p.name)
def test_every_reference_spec_validates_offline(path):
    doc = yaml.safe_load(path.read_text())
    errors = list(_validator().iter_errors(doc))
    assert errors == [], [e.message for e in errors]


@pytest.mark.parametrize(
    "bad",
    [
        specs.chatbot(polices=[]),
        specs.chatbot(apiVersion="harness/v2"),
        specs.chatbot(profile="planner"),
        specs.chatbot(driver={"type": "single_shot", "model": "default", "temperature": 1}),
    ],
)
def test_offline_validation_agrees_on_structural_errors(bad):
    assert list(_validator().iter_errors(bad)), "the offline schema must reject it"
    assert not validate_document(None, bad).ok, "and so must the platform"
