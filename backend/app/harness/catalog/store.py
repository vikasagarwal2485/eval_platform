"""The versioned catalog store (spec `agent-harness-task-catalog`, "The catalog is a versioned, audited platform
resource"; design.md D2): append-only rows, the highest version per name in force, version 1 of `tasks` seeded from
`harness/catalog/tasks.yaml`, an audit event per change, and an impact report over every hosted catalog router."""

from __future__ import annotations

from pathlib import Path

import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import repo
from app.config import ROOT_DIR
from app.harness import audit
from app.harness.catalog.model import TaskCatalog, require_catalog
from app.harness.catalog.resolve import coverage_issues
from app.models import Agent, AgentSpecRevision, HarnessTaskCatalog, utcnow

CATALOG_DIR = ROOT_DIR / "harness" / "catalog"
DEFAULT_CATALOG = "tasks"


class CatalogNotFound(LookupError):
    pass


class CatalogImpact(ValueError):
    """A save that would leave catalog routers unable to hand off some kind; carries the impact report."""

    def __init__(self, impact: list[dict]):
        super().__init__(f"{len(impact)} router(s) would be affected")
        self.impact = impact


def latest_row(session: Session, name: str) -> HarnessTaskCatalog | None:
    return session.scalar(
        select(HarnessTaskCatalog).where(HarnessTaskCatalog.name == name)
        .order_by(HarnessTaskCatalog.version.desc()).limit(1)
    )


def ensure_catalog_seeded(session: Session, name: str = DEFAULT_CATALOG,
                          path: Path | None = None) -> HarnessTaskCatalog | None:
    """Stores version 1 of `name` from `harness/catalog/<name>.yaml` when no version exists yet. Idempotent; returns
    None when the catalog has no version and no shipped file."""
    row = latest_row(session, name)
    if row is not None:
        return row
    path = path or CATALOG_DIR / f"{name}.yaml"
    if not path.exists():
        return None
    cat = require_catalog(yaml.safe_load(path.read_text()))
    row = HarnessTaskCatalog(name=name, version=1, document=cat.normalized(), hash=cat.hash(), updated_by="seed")
    session.add(row)
    session.flush()
    audit.record(session, actor="seed", action="catalog.seed", target_type="catalog", target_id=name,
                 details={"name": name, "version": 1, "hash": row.hash})
    return row


def current(session: Session, name: str = DEFAULT_CATALOG) -> tuple[TaskCatalog, HarnessTaskCatalog]:
    row = ensure_catalog_seeded(session, name)
    if row is None:
        raise CatalogNotFound(f"no task catalog named '{name}' exists")
    return TaskCatalog.model_validate(row.document), row


def versions(session: Session, name: str) -> list[HarnessTaskCatalog]:
    return list(session.scalars(
        select(HarnessTaskCatalog).where(HarnessTaskCatalog.name == name).order_by(HarnessTaskCatalog.version.desc())))


def router_target_kinds(session: Session, handoff_targets: list[str], *, exclude: str | None = None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for name in handoff_targets:
        if name == exclude:
            continue
        agent = repo.get_agent_by_name(session, name)
        if agent is None or (agent.runtime or "external") != "hosted":
            continue
        out.setdefault(agent.kind, []).append(agent.name)
    return out


def impact_report(session: Session, cat: TaskCatalog) -> list[dict]:
    """Every hosted router whose active revision routes by this catalog and could not hand off some kind it can
    produce (spec "A change that strands a router is reported")."""
    from app.harness.spec import AgentSpec, RouterDriver

    out: list[dict] = []
    rows = session.execute(
        select(Agent, AgentSpecRevision).join(AgentSpecRevision, AgentSpecRevision.agent_id == Agent.id)
        .where(Agent.runtime == "hosted", AgentSpecRevision.status == "active")
    ).all()
    for agent, rev in rows:
        spec = AgentSpec.model_validate(rev.spec)
        d = spec.driver
        if not isinstance(d, RouterDriver) or not d.uses_catalog() or d.rules.catalog != cat.name:  # type: ignore[union-attr]
            continue
        problems = coverage_issues(cat, d.kind_map, router_target_kinds(session, d.handoff_targets, exclude=agent.name))
        if problems:
            out.append({"agent_id": agent.id, "agent": agent.name, "revision": rev.number, "problems": problems})
    return out


def save(session: Session, name: str, source, *, actor: str, accept_impact: bool = False
         ) -> tuple[HarnessTaskCatalog, bool, list[dict]]:
    """Validates and stores `source` as the next version of `name` (a no-op when its hash is unchanged). Raises
    `SpecInvalid` for an invalid document and `CatalogImpact` when routers would be stranded and the impact is not
    accepted. Returns (row, created, impact)."""
    from app.harness.validate import Issue, SpecInvalid

    cat = require_catalog(source)
    if cat.name != name:
        raise SpecInvalid([Issue("name", f"the document is catalog '{cat.name}', not '{name}'", "name_fixed")])
    latest = ensure_catalog_seeded(session, name)
    if latest is not None and latest.hash == cat.hash():
        return latest, False, []
    impact = impact_report(session, cat)
    if impact and not accept_impact:
        raise CatalogImpact(impact)
    version = (session.scalar(select(func.max(HarnessTaskCatalog.version)).where(HarnessTaskCatalog.name == name))
               or 0) + 1
    row = HarnessTaskCatalog(name=name, version=version, document=cat.normalized(), hash=cat.hash(),
                             updated_by=actor, updated_at=utcnow())
    session.add(row)
    session.flush()
    audit.record(session, actor=actor, action="catalog.update", target_type="catalog", target_id=name,
                 details={"name": name, "version": version, "previous_version": latest.version if latest else None,
                          "hash": row.hash, "impact_accepted": bool(impact),
                          # which catalog routers the accepted change strands, so the audit trail says who was affected
                          "impacted_agents": [{"agent": e["agent"], "revision": e["revision"]} for e in impact]})
    return row, True, impact


def row_out(row: HarnessTaskCatalog, *, with_document: bool = True) -> dict:
    out = {"name": row.name, "version": row.version, "hash": row.hash, "updated_by": row.updated_by,
           "updated_at": row.updated_at.isoformat() if row.updated_at else None}
    if with_document:
        out["document"] = row.document
        out["document_yaml"] = yaml.safe_dump(row.document, sort_keys=False, allow_unicode=True)
    return out
