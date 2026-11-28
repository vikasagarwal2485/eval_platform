"""`add-harness-task-catalog` task 12.4: migration 0023 converts recorded routing-signal sources to producers, and
back on downgrade (design.md D15)."""

from __future__ import annotations

import json

from sqlalchemy import create_engine, text

from alembic import command
from app.migrate import alembic_config
from tests.harness.test_tiering_migration import _insert_run

OLD = {
    "signal": {
        "guards": {"spam": {"triggered": False, "confidence": 0.97, "source": "classifier"}},
        "intent": {"value": "qa", "confidence": None, "source": "routing_llm"},
        "domain": {"value": "sports", "confidence": 0.9, "source": "classifier"},
        "difficulty": {"value": 0.0, "source": "routing_llm", "band": "simple"},
        "discarded": [], "unmapped": [],
    },
    "shadow": {"classifier": "@azure-openai/gpt-4o-mini", "signal": {
        "guards": {}, "intent": {"value": "qa", "confidence": None, "source": "classifier"}, "domain": None,
        "difficulty": {"value": 0.3, "source": "classifier", "band": "simple"}, "discarded": [], "unmapped": []}},
    "decision": {"action": "handoff"}, "catalog": {"name": "tasks", "version": 1},
    "classifier": "@classifier_model/classifier_model",
}


def _setup(tmp_path):
    url = f"sqlite:///{tmp_path / 'p.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0022")
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_run(conn)
        conn.execute(text("INSERT INTO provider (kind, name, created_at) VALUES ('custom', 'classifier_model', "
                          "'2026-01-01')"))
        conn.execute(text("UPDATE harness_run SET routing_signal = :s"), {"s": json.dumps(OLD)})
    return cfg, eng


def _read(eng) -> dict:
    with eng.connect() as conn:
        raw = conn.execute(text("SELECT routing_signal FROM harness_run")).scalar_one()
    return json.loads(raw) if isinstance(raw, str) else raw


def test_upgrade_converts_sources_to_producers(tmp_path):
    cfg, eng = _setup(tmp_path)
    command.upgrade(cfg, "0023")
    rec = _read(eng)
    sig = rec["signal"]
    assert sig["domain"]["producer"] == {"method": "classifier_head", "step": "classify",
                                         "model": "@classifier_model/classifier_model"}
    assert sig["intent"]["producer"] == {"method": "llm_estimate", "step": "complete"}
    assert sig["difficulty"]["producer"] == {"method": "llm_estimate", "step": "complete"}
    assert sig["guards"]["spam"]["producer"]["method"] == "classifier_head"
    assert not any("source" in (sig[d] or {}) for d in ("intent", "domain", "difficulty"))
    shadow = rec["shadow"]["signal"]  # a chat-model classifier: labels are classifications, difficulty an estimate
    assert shadow["intent"]["producer"] == {"method": "llm_classification", "step": "classify",
                                            "model": "@azure-openai/gpt-4o-mini"}
    assert shadow["difficulty"]["producer"]["method"] == "llm_estimate"


def test_downgrade_restores_the_sources(tmp_path):
    cfg, eng = _setup(tmp_path)
    command.upgrade(cfg, "0023")
    command.downgrade(cfg, "0022")
    rec = _read(eng)
    assert rec["signal"]["domain"]["source"] == "classifier" and rec["signal"]["intent"]["source"] == "routing_llm"
    assert rec["shadow"]["signal"]["difficulty"]["source"] == "classifier"
