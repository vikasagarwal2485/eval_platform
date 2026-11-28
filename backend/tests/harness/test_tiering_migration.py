"""`add-tiered-model-routing` task 5.1: migration 0021 is additive and downgrades cleanly."""

from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.migrate import alembic_config, upgrade_to_head

TIER_TABLES = {"harness_tier_sweep", "harness_tier_sweep_case", "harness_tier_analysis"}
RUN_COLUMNS = {"difficulty", "difficulty_source", "tier_choices"}


def _insert_run(conn) -> None:
    conn.execute(text(
        "INSERT INTO agent (id, name, kind, declared_models, status, token_hash, token_prefix, eval_config, "
        "provider_acks, created_at, playground_eligible, handoff_agent_names, runtime) VALUES (1, 'bot', 'chatbot', "
        "'{}', 'active', 'h', 'p', '{}', '{}', '2026-01-01', 0, '[]', 'hosted')"))
    conn.execute(text(
        "INSERT INTO harness_run (id, agent_id, spec_hash, traffic, turn_external_id, session_external_id, depth, "
        "status, input, output, decisions, usage, spans, started_at) VALUES ('r1', 1, 'h', 'live', 't', 's', 0, 'ok', "
        "'q', 'a', '[]', '{}', '[]', '2026-01-01')"))


def test_upgrade_adds_tier_tables_and_existing_runs_read_back_untiered(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0020")
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_run(conn)
    command.upgrade(cfg, "head")
    assert TIER_TABLES <= set(inspect(eng).get_table_names())
    with eng.connect() as conn:
        row = conn.execute(text("SELECT difficulty, difficulty_source, tier_choices FROM harness_run")).one()
    assert tuple(row) == (None, None, None)


def test_downgrade_removes_tier_tables_and_columns(tmp_path):
    url = f"sqlite:///{tmp_path / 'down.db'}"
    upgrade_to_head(url)
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_run(conn)
    command.downgrade(alembic_config(url), "0020")
    assert not (TIER_TABLES & set(inspect(eng).get_table_names()))
    assert not (RUN_COLUMNS & {c["name"] for c in inspect(eng).get_columns("harness_run")})
    with eng.connect() as conn:
        assert conn.execute(text("SELECT id FROM harness_run")).scalar_one() == "r1"
