"""`add-harness-task-catalog` tasks 1.1-1.3: the `TaskCatalog` document, its validation and its published schema
(spec `agent-harness-task-catalog`, "A task catalog defines guards, intents, domains and difficulty bands")."""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator

from app.harness.catalog.model import TaskCatalog, validate_catalog
from app.harness.schema_gen import CATALOG_SCHEMA_FILE, render_catalog
from tests.harness.catalog_fixtures import catalog, shipped


def _rules(doc) -> set[tuple[str, str]]:
    return {(e["path"], e["rule"]) for e in validate_catalog(doc).as_dict()["errors"]}


def _errors(doc) -> list[dict]:
    return validate_catalog(doc).as_dict()["errors"]


# ------------------------------------------------------------------ 1.1 / 1.3 the shipped catalog
def test_the_shipped_catalog_validates():
    report = validate_catalog(shipped())
    assert report.ok, report.as_dict()
    cat = report.catalog
    assert [g.id for g in cat.guards] == ["spam"]
    assert list(cat.intents) == ["chat", "qa", "support", "reasoning", "generation", "classification"]
    # taxonomy v2: general knowledge goes to a conversational agent, help-center requests to the documents-backed kind
    assert (cat.intents["qa"].target_kind, cat.intents["support"].target_kind) == ("chatbot", "qa")
    assert [b.id for b in cat.bands_sorted()] == ["simple", "moderate", "complex"]
    assert cat.kinds() == {"chatbot", "qa", "reasoning", "generation", "classification"}


@pytest.mark.parametrize("d,band", [(0.0, "simple"), (0.34, "simple"), (0.35, "moderate"), (0.74, "moderate"),
                                    (0.75, "complex"), (1.0, "complex")])
def test_bands_are_half_open_and_the_last_is_closed(d, band):
    assert TaskCatalog.model_validate(shipped()).band_of(d) == band


def test_overrides_pick_the_kind_by_intent_and_band():
    cat = TaskCatalog.model_validate(shipped())
    assert cat.kind_for("qa", "complex") == "reasoning"
    assert cat.kind_for("qa", "simple") == "chatbot"
    assert cat.kind_for("support", "complex") == "qa"  # the override is for general questions only
    assert cat.kind_for("chat", "complex") == "chatbot"


def test_the_normalised_form_keeps_from_and_hashes_stably():
    cat = TaskCatalog.model_validate(shipped())
    assert cat.normalized()["difficulty"]["bands"][0] == {"id": "simple", "from": 0.0, "to": 0.35}
    assert TaskCatalog.model_validate(cat.normalized()).hash() == cat.hash()


def test_the_published_schema_is_current_and_validates_the_shipped_catalog():
    assert CATALOG_SCHEMA_FILE.read_text() == render_catalog(), "run `make harness-schema`"
    validator = Draft202012Validator(json.loads(CATALOG_SCHEMA_FILE.read_text()))
    assert not list(validator.iter_errors(shipped()))
    assert list(validator.iter_errors(catalog(intents={"chat": {"description": "x"}})))  # no target_kind


# ------------------------------------------------------------------ 1.2 validation
def test_a_gap_between_bands_is_rejected():
    doc = catalog(difficulty={"bands": [{"id": "simple", "from": 0, "to": 0.3}, {"id": "complex", "from": 0.5, "to": 1}]})
    errors = _errors(doc)
    assert {"path": "difficulty.bands", "message": "the bands leave [0.3, 0.5) uncovered", "rule": "bands"} in errors


@pytest.mark.parametrize("bands,message", [
    ([{"id": "a", "from": 0.1, "to": 1}], "the bands leave [0, 0.1) uncovered"),
    ([{"id": "a", "from": 0, "to": 0.9}], "the bands leave [0.9, 1] uncovered"),
    ([{"id": "a", "from": 0, "to": 0.6}, {"id": "b", "from": 0.5, "to": 1}], "bands 'a' and 'b' overlap"),
    ([{"id": "a", "from": 0, "to": 0}, {"id": "b", "from": 0, "to": 1}], "band 'a' is empty (0 >= 0)"),
])
def test_bands_must_exactly_cover_0_to_1(bands, message):
    doc = catalog(difficulty={"bands": bands}, overrides=[])
    assert message in [e["message"] for e in _errors(doc)]


def test_a_signal_map_naming_an_undeclared_domain_is_rejected():
    doc = catalog()
    i = next(n for n, s in enumerate(doc["signals"]) if s.get("domain"))
    doc["signals"][i]["domain"]["sports"] = "football"
    assert (f"signals[{i}].domain.sports", "unknown_reference") in _rules(doc)


def test_references_must_be_declared():
    doc = catalog(overrides=[{"intent": "nope", "band": "huge", "target_kind": "x"}])
    doc["signals"][0]["guard"] = "abuse"
    i = len(doc["signals"])
    doc["signals"].append({"head": "topic", "intent": {"x": "shopping"}})
    rules = _rules(doc)
    assert {("overrides[0].intent", "unknown_reference"), ("overrides[0].band", "unknown_reference"),
            ("signals[0].guard", "unknown_reference"), (f"signals[{i}].intent.x", "unknown_reference")} <= rules


def test_duplicates_are_rejected():
    doc = catalog(guards=[shipped()["guards"][0], shipped()["guards"][0]])
    doc["intents"]["qa"]["domains"] = ["world", "world"]
    doc["overrides"] = [doc["overrides"][0], doc["overrides"][0]]
    rules = _rules(doc)
    assert {("guards[1].id", "duplicate_id"), ("intents.qa.domains", "duplicate_id"),
            ("overrides[1]", "duplicate_id")} <= rules


def test_an_intent_needs_a_target_kind_and_unknown_fields_are_rejected():
    doc = catalog()
    del doc["intents"]["chat"]["target_kind"]
    doc["polices"] = []
    errors = _errors(doc)
    assert {"path": "intents.chat.target_kind", "message": "Field required", "rule": "schema"} in errors
    assert any(e["rule"] == "unknown_field" and e["path"] == "polices" for e in errors)


def test_a_signal_map_targets_exactly_one_dimension():
    doc = catalog()
    doc["signals"][1]["guard"] = "spam"
    assert any(e["path"] == "signals[1]" for e in _errors(doc))
    doc = catalog()
    del doc["signals"][0]["label"]
    assert any("needs `label`" in e["message"] for e in _errors(doc))
    doc = catalog()
    doc["signals"][1]["label"] = "World"  # a label map is keyed by label; `label` belongs to a guard
    assert any("belongs to a guard" in e["message"] for e in _errors(doc))


def test_a_stored_catalog_that_says_when_loads_and_is_written_back_as_label():
    """Catalog versions saved before the rename use `when` for a guard's label; they load unchanged."""
    doc = catalog()
    doc["signals"][0]["when"] = doc["signals"][0].pop("label")
    cat = TaskCatalog.model_validate(doc)
    assert cat.signals[0].label == "spam"
    signal = cat.normalized()["signals"][0]
    assert signal["label"] == "spam" and "when" not in signal


def test_the_default_can_only_be_error_and_the_kind_is_fixed():
    assert not validate_catalog(catalog(default={"action": "guess"})).ok
    assert not validate_catalog(catalog(kind="AgentSpec")).ok
    assert not validate_catalog(catalog(apiVersion="harness/v2")).ok
