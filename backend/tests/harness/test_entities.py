"""add-pii-entity-detection tasks 1.2-1.4: the name and postal-address detector (real model)."""

from __future__ import annotations

import pytest

from app.harness.policies import entities as E


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for var in ("EVAL_PII_NER_MODEL", "EVAL_PII_NER_MAX_CHARS", "EVAL_PII_PERSON_IGNORE"):
        monkeypatch.delenv(var, raising=False)
    E.reset()
    yield
    E.reset()


def found(text: str, kinds=("person", "address")) -> list[tuple[str, str]]:
    return [(text[s.start:s.end], s.kind) for s in E.find(text, list(kinds))]


# ------------------------------------------------------------------ 1.2 lifecycle
def test_the_installed_model_is_available():
    assert E.available() and E.unavailable_reason() == ""


def test_a_missing_model_is_unavailable_with_a_reason(monkeypatch):
    monkeypatch.setenv("EVAL_PII_NER_MODEL", "xx_no_such_model")
    assert not E.available()
    assert "xx_no_such_model" in E.unavailable_reason() and "en_core_web_sm" in E.unavailable_reason()
    with pytest.raises(E.DetectionFailed):
        E.find("I am Alberto", ["person"])


def test_detection_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("EVAL_PII_NER_MODEL", "off")
    assert not E.available() and "EVAL_PII_NER_MODEL=off" in E.unavailable_reason()


def test_a_text_over_the_cap_fails_detection(monkeypatch):
    monkeypatch.setenv("EVAL_PII_NER_MAX_CHARS", "50")
    with pytest.raises(E.DetectionFailed, match="EVAL_PII_NER_MAX_CHARS"):
        E.find("x" * 51, ["person"])
    assert E.find("x" * 51, ["email"]) == []  # no entity kind asked for: nothing to detect, nothing fails


def test_an_entity_across_a_chunk_boundary_is_found(monkeypatch):
    monkeypatch.setattr(E, "CHUNK", 60)
    monkeypatch.setattr(E, "OVERLAP", 30)
    text = "Some filler words here to pad it out a bit. Hello, my name is Alberto Rossi and I need help."
    assert ("Alberto Rossi", "person") in found(text, ["person"])


def test_a_model_error_fails_detection(monkeypatch):
    E.warm()

    def boom(_text):
        raise ValueError("broken")

    monkeypatch.setattr(E, "_nlp", boom)
    with pytest.raises(E.DetectionFailed, match="broken"):
        E.find("I am Alberto", ["person"])


# ------------------------------------------------------------------ 1.3 person
@pytest.mark.parametrize("text, name", [
    ("I am Alberto and i got charged twice in last invoice ABC-202611 and not refunded.", "Alberto"),
    ("i'm alberto, my card was charged twice", "alberto"),
    ("hi, i am priya sharma and need help", "priya sharma"),
    ("My name is john", "john"),
    ("Dr. Smith said the refund was approved", "Smith"),
    ("Thanks,\nMaria", "Maria"),
])
def test_names_are_found(text, name):
    assert found(text, ["person"]) == [(name, "person")]


@pytest.mark.parametrize("text", [
    "How do I reset my password in Acme Cloud Console?",
    "i am happy with it",
    "this is urgent please",
    "I am not sure the invoice is right",
    "i am unable to login",
])
def test_words_that_are_not_names(text):
    assert found(text, ["person"]) == []


def test_operators_can_ignore_more_words(monkeypatch):
    monkeypatch.setenv("EVAL_PII_PERSON_IGNORE", "Zephyr")
    assert found("Zephyr Johnson keeps crashing on start", ["person"]) == []


# ------------------------------------------------------------------ 1.4 address
@pytest.mark.parametrize("text, address", [
    ("please ship it to 221B Baker Street, London NW1 6XE", "221B Baker Street, London NW1 6XE"),
    ("Send to 1600 Pennsylvania Avenue NW, Washington, DC 20500", "1600 Pennsylvania Avenue NW, Washington, DC 20500"),
    ("Flat 3, 12 MG Road, Bengaluru 560001", "Flat 3, 12 MG Road, Bengaluru 560001"),
    ("i live at 42 elm street", "42 elm street"),
    ("Austin, TX 78701", "Austin, TX 78701"),
    ("my zip is 94103", "94103"),
    ("postcode SW1A 1AA please", "SW1A 1AA"),
])
def test_addresses_are_found(text, address):
    assert found(text, ["address"]) == [(address, "address")]


@pytest.mark.parametrize("text", [
    "What is the weather in London today?",
    "I live in Paris, France",
    "invoice ABC-202611 was charged twice",
    "order 12345 arrived late",
    "I paid 20 dollars on the road",
    "we have 3 St Patrick events",
])
def test_things_that_are_not_addresses(text):
    assert found(text, ["address"]) == []


def test_only_the_kinds_asked_for():
    text = "I am Alberto, ship it to 221B Baker Street"
    assert found(text, ["person"]) == [("Alberto", "person")]
    assert found(text, ["address"]) == [("221B Baker Street", "address")]
