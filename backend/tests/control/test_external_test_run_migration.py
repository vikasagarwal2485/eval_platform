"""`add-external-test-run-ledger` task 1.1: migration 0032 adds the external test-run ledger and the grant links,
keeps existing grants and turns, and downgrades cleanly."""

from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.migrate import alembic_config


def _seed(conn) -> None:
    conn.execute(text(
        "INSERT INTO agent (id, name, kind, declared_models, status, token_hash, token_prefix, eval_config, "
        "provider_acks, created_at, playground_eligible, handoff_agent_names, runtime, policy_fallbacks, "
        "connector_allowlist) VALUES (1, 'support-agent', 'qa', '{\"default\": \"qwen3:8b\"}', 'active', 'h', 'p', "
        "'{}', '[]', '2026-01-01', 1, '[]', 'external', '{}', '[]')"))
    conn.execute(text(
        "INSERT INTO control_test_grant (id, agent_id, token_hash, created_by, created_at, expires_at) "
        "VALUES (7, 1, 'x', 'ops', '2026-01-01', '2026-01-02')"))
    conn.execute(text("INSERT INTO agent_session (id, agent_id, external_id, started_at, last_event_at) "
                      "VALUES (1, 1, 's1', '2026-01-01', '2026-01-01')"))
    conn.execute(text(
        "INSERT INTO agent_turn (id, agent_id, session_id, external_id, seq, status, input, output, traffic, "
        "models, models_unknown, truncated, started_at, created_at) "
        "VALUES (3, 1, 1, 't-old', 0, 'ok', 'q', 'a', 'test', '[]', 0, 0, '2026-01-01', '2026-01-01')"))


def test_upgrade_adds_the_ledger_and_keeps_existing_rows_unlinked(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0031")
    eng = create_engine(url)
    with eng.begin() as conn:
        _seed(conn)
    command.upgrade(cfg, "0032")
    insp = inspect(eng)
    assert "external_test_run" in insp.get_table_names()
    assert "test_run_id" in {c["name"] for c in insp.get_columns("control_test_grant")}
    assert "test_grant_id" in {c["name"] for c in insp.get_columns("agent_turn")}
    with eng.connect() as conn:
        assert conn.execute(text("SELECT test_run_id FROM control_test_grant WHERE id = 7")).scalar() is None
        assert conn.execute(text("SELECT test_grant_id FROM agent_turn WHERE id = 3")).scalar() is None

    command.downgrade(cfg, "0031")
    insp = inspect(eng)
    assert "external_test_run" not in insp.get_table_names()
    assert "test_grant_id" not in {c["name"] for c in insp.get_columns("agent_turn")}
    with eng.connect() as conn:  # nothing else lost
        assert conn.execute(text("SELECT COUNT(*) FROM control_test_grant")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM agent_turn")).scalar() == 1
