"""`add-config-first-agent-harness` task 1.3: migration 0020 is additive - existing agents read back as
`runtime: external`, and it downgrades cleanly."""

from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.migrate import alembic_config, upgrade_to_head

HARNESS_TABLES = {
    "agent_spec_revision",
    "harness_connector",
    "harness_org_policy",
    "harness_run",
    "harness_audit_event",
}


def _insert_agent(conn) -> None:
    conn.execute(
        text(
            "INSERT INTO agent (id, name, kind, declared_models, status, token_hash, token_prefix, eval_config, "
            "provider_acks, created_at, playground_eligible, handoff_agent_names) VALUES (1, 'old-bot', 'chatbot', "
            "'{\"default\": \"qwen3:8b\"}', 'active', 'h', 'p', '{}', '{}', '2026-01-01', 0, '[]')"
        )
    )


def test_existing_agents_read_back_as_external(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0019")
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_agent(conn)
    command.upgrade(cfg, "head")
    with eng.connect() as conn:
        row = conn.execute(text("SELECT runtime, active_revision_id FROM agent WHERE id = 1")).one()
    # add-external-agent-policy-specs (migration 0031): an external agent now has an active governance revision 1
    assert row[0] == "external" and row[1] is not None
    assert HARNESS_TABLES <= set(inspect(eng).get_table_names())


def test_downgrade_removes_harness_tables_and_columns(tmp_path):
    url = f"sqlite:///{tmp_path / 'down.db'}"
    upgrade_to_head(url)
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_agent(conn)
    command.downgrade(alembic_config(url), "0019")
    tables = set(inspect(eng).get_table_names())
    assert not (HARNESS_TABLES & tables)
    cols = {c["name"] for c in inspect(eng).get_columns("agent")}
    assert "runtime" not in cols and "active_revision_id" not in cols
    with eng.connect() as conn:
        assert conn.execute(text("SELECT name FROM agent")).scalar_one() == "old-bot"
