"""`make harness-seed` (add-config-first-agent-harness, design.md Migration Plan step 3).

Registers, if missing:
- the `classifier_model` custom-kind provider and its `classifier_model` model, which the reference routers'
  classifier slot names (`@classifier_model/classifier_model`; base URL from `EVAL_CLASSIFIER_URL`, default
  http://127.0.0.1:8765 - the router script's own default). An existing registration of that name is reused as is;
- the `kb-search` connector: the reference knowledge base under `harness/connectors/kb_search`;
- the `helpdesk` connector: the reference ticketing system under `harness/connectors/helpdesk`;
- every reference spec under `harness/reference/` as a hosted agent (names end in `-hosted`, so they sit side by
  side with the script agents for comparison), in dependency order (hand-off targets before the router);
- the shared task catalog `tasks` (add-harness-task-catalog), version 1 from `harness/catalog/tasks.yaml`, only
  when the platform has no version of it yet;
- the tiered reference pattern (add-tiered-model-routing, design.md D11): `chatbot-tiered`, `reasoning-tiered` and
  the `default-router-agent` that hands off to them. Their `high` tiers name an Azure OpenAI provider called
  `azure-openai`; while none is registered they are registered with their local tiers only, and a note says how to
  add the `high` tier later.

Idempotent: anything already registered is left untouched, so a second run changes nothing. Each new agent's
ingest token is printed once (it is not needed for a hosted agent to run).
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from sqlalchemy.orm import Session

from app import repo
from app.config import ROOT_DIR, Settings, load_settings
from app.harness import connectors, governance
from app.harness.validate import SpecInvalid

REFERENCE_DIR = ROOT_DIR / "harness" / "reference"
ORDER = ["chatbot", "reasoning", "router", "classification", "generation", "qa"]
TIERED_ORDER = ["chatbot-tiered", "reasoning-tiered", "default-router"]
AZURE_PROVIDER = "azure-openai"
# The context classifier the reference routers' `classification` slot names: `@classifier_model/classifier_model`.
CLASSIFIER_PROVIDER = "classifier_model"
CLASSIFIER_MODEL = "classifier_model"
ACTOR = "harness-seed"

CONNECTORS = [
    connectors.ConnectorIn(
        name="kb-search", transport="mcp_stdio",
        stdio={"interpreter": "backend", "args": ["-m", "harness.connectors.kb_search.server"], "cwd": "."},
        tools=["search"], timeout_s=30,
    ),
    # add-human-handoff-ledger: the reference ticketing system the org baseline's `billing-support` destination
    # delivers to (`helpdesk.create_ticket`)
    connectors.ConnectorIn(
        name="helpdesk", transport="mcp_stdio",
        stdio={"interpreter": "backend", "args": ["-m", "harness.connectors.helpdesk.server"], "cwd": "."},
        tools=["create_ticket"], timeout_s=30,
    ),
]


def without_cloud_tier(spec: dict, provider: str = AZURE_PROVIDER) -> tuple[dict, list[str]]:
    """`spec` with every tier naming `provider` removed (and the threshold above it), plus the removed tier paths -
    so the tiered reference agents run on local models only until that provider is registered."""
    import copy

    out = copy.deepcopy(spec)
    removed: list[str] = []
    for slot, entry in (out.get("models") or {}).items():
        if not isinstance(entry, dict) or "tiers" not in entry:
            continue
        order = [t for t in ("low", "medium", "high") if t in entry["tiers"]]
        for tier in reversed(order):
            ref = entry["tiers"][tier]
            ref = ref.get("model") if isinstance(ref, dict) else ref
            if isinstance(ref, str) and ref.startswith(f"@{provider}/") and len(entry["tiers"]) > 2:
                idx = order.index(tier)
                del entry["tiers"][tier]
                del entry["thresholds"][idx - 1]
                order.remove(tier)
                removed.append(f"models.{slot}.tiers.{tier}")
                if entry["default"] == tier:
                    entry["default"] = order[-1]
    return out, removed


def reference_specs(directory: Path = REFERENCE_DIR, order: list[str] | None = None) -> list[tuple[str, dict]]:
    out = []
    for name in order or ORDER:
        path = directory / f"{name}.yaml"
        if path.exists():
            out.append((name, yaml.safe_load(path.read_text())))
    return out


def seed(session: Session, settings: Settings, *, log=print) -> dict:
    created: dict[str, list[str]] = {"providers": [], "connectors": [], "agents": []}
    classifier = repo.get_provider_by_name(session, CLASSIFIER_PROVIDER)
    if classifier is None:
        classifier = repo.create_provider(
            session, kind="custom", name=CLASSIFIER_PROVIDER, key_env=None,
            base_url=os.environ.get("EVAL_CLASSIFIER_URL", "http://127.0.0.1:8765"), ack_at=None,
        )
        created["providers"].append(CLASSIFIER_PROVIDER)
    from sqlalchemy import select

    from app.models import RegisteredModel

    has_model = session.scalar(select(RegisteredModel.id).where(
        RegisteredModel.provider_id == classifier.id, RegisteredModel.model_id == CLASSIFIER_MODEL))
    if has_model is None:
        repo.add_registered_model(session, classifier.id, CLASSIFIER_MODEL, classification=True)
    for data in CONNECTORS:
        if connectors.get_by_name(session, data.name) is None:
            connectors.create(session, data, actor=ACTOR)
            created["connectors"].append(data.name)
    session.flush()
    # add-harness-task-catalog: the shared task catalog the catalog routers resolve by (version 1 from
    # harness/catalog/tasks.yaml, only when no version exists - a catalog edited on the platform is never overwritten).
    from app.harness.catalog.store import ensure_catalog_seeded, latest_row

    if latest_row(session, "tasks") is None and ensure_catalog_seeded(session) is not None:
        log("seeded task catalog 'tasks' v1 from harness/catalog/tasks.yaml")
    has_azure = repo.get_provider_by_name(session, AZURE_PROVIDER) is not None
    for name, spec in reference_specs() + reference_specs(order=TIERED_ORDER):
        if repo.get_agent_by_name(session, spec["name"]) is not None:
            continue
        if name in TIERED_ORDER and not has_azure:
            spec, removed = without_cloud_tier(spec)
            if removed:
                log(f"{spec['name']}: no '{AZURE_PROVIDER}' provider is registered, so its high tier(s) "
                    f"({', '.join(removed)}) were left out; register an Azure OpenAI provider named "
                    f"'{AZURE_PROVIDER}', then create, stage and promote a revision that adds them back "
                    "(harness/README.md, 'Tiered model routing')")
        try:
            try:
                with session.begin_nested():
                    result = governance.register_hosted(session, spec, actor=ACTOR, settings=settings)
            except repo.AckRequired as exc:
                # The seed never acknowledges data sharing on the operator's behalf: without the acknowledgment the
                # Azure tiers are left out exactly as when the provider is not registered.
                if name not in TIERED_ORDER:
                    raise
                spec, removed = without_cloud_tier(spec)
                log(f"{spec['name']}: {exc} Its high tier(s) ({', '.join(removed)}) were left out; acknowledge data "
                    f"sharing with '{AZURE_PROVIDER}' for this agent, then create, stage and promote a revision that "
                    "adds them back")
                result = governance.register_hosted(session, spec, actor=ACTOR, settings=settings)
        except SpecInvalid as exc:
            log(f"skipped {spec['name']}: {exc}")
            continue
        session.flush()
        created["agents"].append(spec["name"])
        log(f"registered {spec['name']} (ingest token, shown once: {result['token']}; "
            f"gateway key: {result['gateway_key_mint'].get('status')})")
    return created


def main() -> None:
    from app.db import make_engine, make_session_factory
    from app.harness.org_policy import ensure_seeded
    from app.migrate import upgrade_to_head

    settings = load_settings()
    upgrade_to_head(settings.db_url)
    factory = make_session_factory(make_engine(settings.db_url))
    with factory() as session:
        ensure_seeded(session)
        created = seed(session, settings)
        session.commit()
    if not any(created.values()):
        print("harness seed: everything is already registered; nothing to do")
    else:
        print(f"harness seed: {created}")


if __name__ == "__main__":
    main()
