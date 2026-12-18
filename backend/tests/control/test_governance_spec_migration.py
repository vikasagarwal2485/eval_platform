"""`add-external-agent-policy-specs` task 8.1: migration 0031 gives every external agent an equivalent active
governance revision 1, and downgrades without losing the agent's governance columns."""

from __future__ import annotations

import json

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from alembic import command
from app.migrate import alembic_config


def _insert_agents(conn) -> None:
    for agent_id, name, runtime, cls, mode, fallbacks, connectors in (
        (1, "support-agent", "external", "confidential", "monitor", {"default": "gemma4:e4b"}, ["kb-search"]),
        (2, "bot-hosted", "hosted", None, None, {}, []),
        (3, "plain", "external", None, None, {}, []),
    ):
        conn.execute(text(
            "INSERT INTO agent (id, name, kind, declared_models, status, token_hash, token_prefix, eval_config, "
            "provider_acks, created_at, playground_eligible, handoff_agent_names, runtime, data_classification, "
            "enforcement_mode, policy_fallbacks, connector_allowlist) VALUES (:id, :name, 'chatbot', "
            "'{\"default\": \"qwen3:8b\"}', 'active', 'h', 'p', '{}', '{}', '2026-01-01', 0, '[]', :runtime, :cls, "
            ":mode, :fb, :conn)"),
            {"id": agent_id, "name": name, "runtime": runtime, "cls": cls, "mode": mode,
             "fb": json.dumps(fallbacks) if fallbacks is not None else None,
             "conn": json.dumps(connectors) if connectors is not None else None})


def test_external_agents_get_an_equivalent_active_revision_1(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0030")
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_agents(conn)
    command.upgrade(cfg, "head")
    with eng.connect() as conn:
        revs = {r.agent_id: r for r in conn.execute(text(
            "SELECT agent_id, number, status, spec, created_by FROM agent_spec_revision")).fetchall()}
        active = dict(conn.execute(text("SELECT id, active_revision_id FROM agent")).fetchall())
        audits = conn.execute(text("SELECT target_id FROM harness_audit_event WHERE actor = 'migration'")).fetchall()
    assert set(revs) == {1, 3}  # the hosted agent is untouched
    spec = json.loads(revs[1].spec)
    assert (revs[1].number, revs[1].status, revs[1].created_by) == (1, "active", "migration")
    assert spec == {"apiVersion": "harness/v1", "kind": "ExternalAgentSpec", "data_classification": "confidential",
                    "enforcement_mode": "monitor", "policy_fallbacks": {"default": "gemma4:e4b"},
                    "connectors": ["kb-search"], "policies": [], "budgets": {}}
    assert json.loads(revs[3].spec)["data_classification"] == "internal"
    assert active[1] is not None and active[2] is None
    assert sorted(a.target_id for a in audits) == ["1", "3"]

    # the resolver decides under revision 1, with exactly the agent's previous settings
    from app.control import governance_spec
    from app.models import Agent

    with Session(eng) as session:
        agent = session.get(Agent, 1)
        resolved = governance_spec.resolve(session, agent)
        assert resolved.revision == 1
        assert governance_spec.normalized(resolved.spec) == governance_spec.from_agent(agent)


def test_downgrade_removes_the_revisions_and_keeps_the_columns(tmp_path):
    url = f"sqlite:///{tmp_path / 'down.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0030")
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_agents(conn)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0030")
    assert "control_test_grant" not in set(inspect(eng).get_table_names())
    assert "traffic" not in {c["name"] for c in inspect(eng).get_columns("agent_turn")}
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM agent_spec_revision")).scalar() == 0
        row = conn.execute(text("SELECT data_classification, connector_allowlist FROM agent WHERE id = 1")).one()
    assert row.data_classification == "confidential" and json.loads(row.connector_allowlist) == ["kb-search"]


def test_spec_kind_is_renamed_with_its_hash_and_back(tmp_path):
    """0034: stored revisions move to `ExternalAgentSpec`, with the hash the application would compute."""
    from app.harness.hashing import content_hash

    url = f"sqlite:///{tmp_path / 'kind.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0030")
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_agents(conn)
    command.upgrade(cfg, "0033")
    with eng.connect() as conn:
        before = conn.execute(text("SELECT spec, spec_hash FROM agent_spec_revision WHERE agent_id = 1")).one()
    assert json.loads(before.spec)["kind"] == "ExternalGovernanceSpec"
    command.upgrade(cfg, "0034")
    with eng.connect() as conn:
        after = conn.execute(text("SELECT spec, spec_hash FROM agent_spec_revision WHERE agent_id = 1")).one()
    spec = json.loads(after.spec)
    assert spec["kind"] == "ExternalAgentSpec" and after.spec_hash == content_hash(spec) != before.spec_hash
    command.downgrade(cfg, "0033")
    with eng.connect() as conn:
        again = conn.execute(text("SELECT spec, spec_hash FROM agent_spec_revision WHERE agent_id = 1")).one()
    assert json.loads(again.spec)["kind"] == "ExternalGovernanceSpec" and again.spec_hash == before.spec_hash
