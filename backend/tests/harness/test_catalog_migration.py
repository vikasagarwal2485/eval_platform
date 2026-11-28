"""`add-harness-task-catalog` task 2.1: migration 0022 is additive and downgrades cleanly."""

from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.migrate import alembic_config, upgrade_to_head
from tests.harness.test_tiering_migration import _insert_run

RUN_COLUMNS = {"routing_signal", "route_intent", "route_domain"}


def test_upgrade_adds_the_catalog_table_and_existing_runs_read_back_unrouted(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "0021")
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_run(conn)
    command.upgrade(cfg, "head")
    assert "harness_task_catalog" in inspect(eng).get_table_names()
    with eng.connect() as conn:
        row = conn.execute(text("SELECT routing_signal, route_intent, route_domain FROM harness_run")).one()
    assert tuple(row) == (None, None, None)


def test_downgrade_removes_the_catalog_table_and_columns(tmp_path):
    url = f"sqlite:///{tmp_path / 'down.db'}"
    upgrade_to_head(url)
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_run(conn)
    command.downgrade(alembic_config(url), "0021")
    assert "harness_task_catalog" not in inspect(eng).get_table_names()
    assert not (RUN_COLUMNS & {c["name"] for c in inspect(eng).get_columns("harness_run")})
    with eng.connect() as conn:
        assert conn.execute(text("SELECT id FROM harness_run")).scalar_one() == "r1"
