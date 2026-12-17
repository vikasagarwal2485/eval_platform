"""Candidate classifiers: registration, evaluation against the current classifier, gates, promotion and rollback (spec
`classifier-release`; design.md D11, D12).

A candidate is served by its own classifier server, registered as a custom-kind provider. Promotion repoints the
production classifier provider at it and saves the catalog with the thresholds measured for it - in one transaction,
because thresholds only make sense with the model they were measured on. Nothing is ever promoted automatically.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import repo
from app.harness import audit
from app.harness.catalog import signal
from app.harness.catalog.model import TaskCatalog
from app.harness.catalog.store import CatalogImpact, impact_report
from app.harness.catalog.store import save as save_catalog
from app.harness.classifier_versions import combined
from app.harness.improvement.compare import DIMENSIONS
from app.harness.improvement.labeller import _values as frozen_values
from app.harness.improvement.review import _turn_text
from app.harness.improvement.router import router_models
from app.models import Agent, HarnessClassifierRelease, HarnessGoldTurn, HarnessLabelItem, iso_utc, utcnow

THRESHOLDS = [round(0.5 + 0.05 * i, 2) for i in range(10)]  # 0.5 .. 0.95
FRESH_GOLD_TOLERANCE, FROZEN_GOLD_TOLERANCE, MIN_ROWS = 0.01, 0.02, 30
FROZEN_FIELD = {"intent": "intent_macro_f1", "domain": "label_macro_f1"}
BATCH = 64


class ReleaseRejected(ValueError):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _utc(dt: datetime) -> datetime:
    """A cut-off given with any offset (`+05:30` from IST), stored as UTC: SQLite keeps the wall-clock time and drops
    the offset, and every comparison reads it back as UTC. A cut-off without an offset is taken as UTC."""
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _provider_name(ref: str | None) -> str | None:
    """`@classifier_model/classifier_model` -> `classifier_model`."""
    if not ref or not ref.startswith("@") or "/" not in ref:
        return None
    return ref[1:].split("/", 1)[0]


def _head_of(cat: TaskCatalog, dimension: str) -> str | None:
    """The signal head that feeds a dimension (`band` is the difficulty map)."""
    for m in cat.signals:
        if (dimension == "intent" and m.intent) or (dimension == "domain" and m.domain) or (
                dimension == "band" and m.difficulty):
            return m.head
    return None


async def _tasks(base_url: str, transport) -> dict[str, dict]:
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        resp = await client.get(f"{base_url.rstrip('/')}/tasks")
        resp.raise_for_status()
        return {t["task"]: t for t in resp.json().get("tasks") or [] if isinstance(t, dict) and t.get("task")}


def _mapped(cat: TaskCatalog, head: str) -> set[str]:
    out: set[str] = set()
    for m in cat.signals:
        if m.head == head:
            out |= set(m.intent or {}) | set(m.domain or {}) | set(m.difficulty or {})
            if m.label:
                out.add(m.label)
    return out


async def register(session: Session, agent: Agent, cat: TaskCatalog, *, candidate_provider: str,
                   training_cutoff: datetime, frozen_gold: dict | None, baseline_frozen_gold: dict | None,
                   actor: str, transport=None) -> HarnessClassifierRelease:
    models = router_models(session, agent)
    production = _provider_name(models.classifier) if models else None
    if models is None or models.classifier_endpoint is None or production is None:
        raise ReleaseRejected("not_custom_classifier", f"'{agent.name}' does not route with a custom-kind classifier")
    provider = repo.get_provider_by_name(session, candidate_provider)
    if provider is None or provider.kind != "custom" or not provider.base_url:
        raise ReleaseRejected("unknown_provider", f"'{candidate_provider}' is not a registered custom-kind provider")
    if candidate_provider == production:
        raise ReleaseRejected("same_provider", "the candidate must be served by its own provider")
    try:
        candidate_tasks = await _tasks(provider.base_url, transport)
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise ReleaseRejected("unreachable", f"the candidate at {provider.base_url} does not answer: {exc}") from None
    try:
        current_tasks = await _tasks(models.classifier_endpoint, transport)
    except (httpx.HTTPError, ValueError, KeyError):
        current_tasks = {}
    heads = sorted({m.head for m in cat.signals})
    problems = []
    for head in heads:
        if head not in candidate_tasks:
            problems.append(f"head '{head}' is missing")
            continue
        known = _mapped(cat, head) | set((current_tasks.get(head) or {}).get("labels") or [])
        for label in candidate_tasks[head].get("labels") or []:
            if label not in known:
                problems.append(f"head '{head}' can emit '{label}', which the catalog's signal maps do not map")
    if problems:
        raise ReleaseRejected("unmapped_labels", "; ".join(problems))
    version = combined({h: t["version"] for h, t in candidate_tasks.items() if isinstance(t.get("version"), str)},
                       heads)
    row = HarnessClassifierRelease(
        agent_id=agent.id, provider=production, candidate_provider=candidate_provider, endpoint=provider.base_url,
        version=version, training_cutoff=_utc(training_cutoff),
        frozen_gold={"candidate": frozen_gold, "baseline": baseline_frozen_gold} if frozen_gold else None,
        evaluation={}, gates={}, recommended={}, status="registered", created_by=actor)
    session.add(row)
    session.flush()
    audit.record(session, actor=actor, action="classifier.register", target_type="agent", target_id=agent.id,
                 details={"release_id": row.id, "candidate_provider": candidate_provider, "version": version})
    return row


# ------------------------------------------------------------------ evaluation (spec "A release is evaluated ...")
def evaluation_rows(session: Session, release: HarnessClassifierRelease) -> dict[str, list[dict]]:
    """`fresh_gold`: every gold turn. `post_cutoff`: reviewed and agreed rows labelled after the training cut-off (rows
    from before it may have been in the candidate's training data). Labels are catalog values per dimension."""
    gold = list(session.scalars(select(HarnessGoldTurn).where(HarnessGoldTurn.agent_id == release.agent_id)))
    gold_runs = {g.run_id for g in gold}
    fresh = [{"run_id": g.run_id, "text": _turn_text(session, g.run_id), "labels": dict(g.labels or {})} for g in gold]
    cutoff = release.training_cutoff.replace(tzinfo=None)
    by_run: dict[str, dict] = defaultdict(dict)
    for item in session.scalars(select(HarnessLabelItem).where(
            HarnessLabelItem.agent_id == release.agent_id, HarnessLabelItem.destination == "train",
            HarnessLabelItem.status.in_(("auto", "resolved")))):
        when = (item.resolved_at or item.created_at).replace(tzinfo=None)
        if when <= cutoff or item.run_id in gold_runs:
            continue
        by_run[item.run_id][item.dimension] = item.final_value
    post = [{"run_id": r, "text": _turn_text(session, r), "labels": labels} for r, labels in by_run.items()]
    return {"fresh_gold": [r for r in fresh if r["text"]], "post_cutoff": [r for r in post if r["text"]]}


async def _classify(base_url: str, texts: list[str], cat: TaskCatalog, transport) -> list[dict]:
    out = []
    async with httpx.AsyncClient(timeout=60.0, transport=transport) as client:
        for i in range(0, len(texts), BATCH):
            chunk = texts[i:i + BATCH]
            resp = await client.post(f"{base_url.rstrip('/')}/classify", json={"texts": chunk})
            resp.raise_for_status()
            results = resp.json()["results"]
            out += [signal.own_view(cat, signal.from_custom(cat, r)) for r in results]
    return out


def _metrics(rows: list[dict], views: list[dict], dim: str) -> dict:
    pairs = [(r["labels"][dim], (v.get(dim) or {}).get("value"), (v.get(dim) or {}).get("confidence") or 0.0)
             for r, v in zip(rows, views, strict=True) if r["labels"].get(dim) is not None]
    n = len(pairs)
    correct = sum(truth == pred for truth, pred, _ in pairs)
    labels = sorted({t for t, _, _ in pairs})
    f1s = []
    for label in labels:
        tp = sum(t == label and p == label for t, p, _ in pairs)
        fp = sum(t != label and p == label for t, p, _ in pairs)
        fn = sum(t == label and p != label for t, p, _ in pairs)
        f1s.append(2 * tp / (2 * tp + fp + fn) if tp else 0.0)
    table = []
    for th in THRESHOLDS:
        kept = [(t, p) for t, p, c in pairs if c >= th]
        table.append({"threshold": th, "coverage": round(len(kept) / n, 4) if n else None,
                      "accuracy": round(sum(t == p for t, p in kept) / len(kept), 4) if kept else None})
    return {"rows": n, "accuracy": round(correct / n, 4) if n else None,
            "macro_f1": round(sum(f1s) / len(f1s), 4) if f1s else None, "by_threshold": table}


def _accuracy_at(table: list[dict], threshold: float) -> float | None:
    """Accuracy among rows at or above `threshold` - the nearest measured threshold at or below it."""
    best = None
    for entry in table:
        if entry["threshold"] <= threshold + 1e-9:
            best = entry
    return best["accuracy"] if best else None


BASES = ("fresh_gold", "frozen_gold", "both")


def attach_frozen_gold(release: HarnessClassifierRelease, frozen_gold: dict,
                       baseline_frozen_gold: dict | None) -> None:
    """Attach llms `route_eval` reports on the frozen gold set to a registered release: the candidate's, and the current
    classifier's unless a promoted release already holds one. Each must carry the classifier backend's macro-F1."""
    for name, report in (("candidate", frozen_gold), ("current classifier", baseline_frozen_gold)):
        if report is None:
            continue
        values = frozen_values(_classifier_backend(report))
        if not any(values[f] is not None for f in FROZEN_FIELD.values()):
            raise ReleaseRejected("invalid_report", f"the {name} report has no `classifier` backend with intent or "
                                                    "label macro-F1 - run route_eval with `--backend classifier`")
    if release.status in ("promoted", "superseded", "rolled_back"):
        raise ReleaseRejected("already_promoted", f"release {release.id} is {release.status}", 409)
    kept = (release.frozen_gold or {}).get("baseline")
    release.frozen_gold = {"candidate": frozen_gold, "baseline": baseline_frozen_gold or kept}


async def evaluate(session: Session, release: HarnessClassifierRelease, cat: TaskCatalog, *, current_endpoint: str,
                   transport=None, basis: str = "both") -> HarnessClassifierRelease:
    """`basis` picks the gates that decide the release: `fresh_gold` (the router's reviewed gold turns),
    `frozen_gold` (the attached llms reports) or `both`. The rows are classified either way, for the recommended
    thresholds."""
    if basis not in BASES:
        raise ReleaseRejected("invalid_basis", f"basis must be one of {', '.join(BASES)}")
    if basis == "frozen_gold" and not (release.frozen_gold or {}).get("candidate"):
        raise ReleaseRejected("no_frozen_gold", "attach the candidate's frozen-gold report before evaluating on it")
    sets = evaluation_rows(session, release)
    evaluation: dict = {"sets": {}, "current_endpoint": current_endpoint, "basis": basis}
    combined_rows: list[dict] = []
    views: dict[str, list] = {"candidate": [], "current": []}
    for name, rows in sets.items():
        texts = [r["text"] for r in rows]
        cand = await _classify(release.endpoint, texts, cat, transport) if texts else []
        cur = await _classify(current_endpoint, texts, cat, transport) if texts else []
        evaluation["sets"][name] = {dim: {"candidate": _metrics(rows, cand, dim), "current": _metrics(rows, cur, dim)}
                                    for dim in DIMENSIONS}
        combined_rows += rows
        views["candidate"] += cand
        views["current"] += cur

    # recommended thresholds (design.md D12): per head, the lowest threshold at which the candidate is at least as
    # accurate as the current classifier at the catalog's current threshold, on fresh gold plus post-cut-off rows
    recommended, notes = {}, []
    for dim in DIMENSIONS:
        head = _head_of(cat, dim)
        current_threshold = next((m.min_confidence for m in cat.signals if m.head == head), None)
        if head is None or current_threshold is None:
            continue
        cand = _metrics(combined_rows, views["candidate"], dim)["by_threshold"]
        cur_acc = _accuracy_at(_metrics(combined_rows, views["current"], dim)["by_threshold"], current_threshold)
        pick = next((e["threshold"] for e in cand
                     if cur_acc is not None and e["accuracy"] is not None and e["accuracy"] >= cur_acc), None)
        if pick is None:
            recommended[head] = current_threshold
            notes.append(f"{head}: no threshold matched the current accuracy; kept {current_threshold}")
        else:
            recommended[head] = pick
    evaluation["notes"] = notes
    release.evaluation, release.recommended = evaluation, recommended
    release.gates, release.status = _gates(session, release, evaluation, basis)
    return release


def _gates(session: Session, release: HarnessClassifierRelease, evaluation: dict,
           basis: str = "both") -> tuple[dict, str]:
    gates: dict[str, dict] = {}
    fresh = evaluation["sets"].get("fresh_gold", {})
    for dim in (DIMENSIONS if basis in ("fresh_gold", "both") else ()):
        m = fresh.get(dim)
        if not m or m["candidate"]["rows"] < MIN_ROWS:
            gates[f"fresh_gold:{dim}"] = {"result": "insufficient", "rows": (m or {}).get("candidate", {}).get("rows", 0)}
            continue
        cand, cur = m["candidate"]["accuracy"], m["current"]["accuracy"]
        ok = cand >= cur - FRESH_GOLD_TOLERANCE
        gates[f"fresh_gold:{dim}"] = {"result": "met" if ok else "missed", "candidate": cand, "current": cur,
                                      "tolerance": FRESH_GOLD_TOLERANCE}
    frozen = release.frozen_gold or {}
    baseline = frozen.get("baseline") or _promoted_frozen(session, release.provider)
    for dim, field in (FROZEN_FIELD.items() if basis in ("frozen_gold", "both") else ()):
        if not frozen.get("candidate"):
            continue
        if not baseline:
            gates[f"frozen_gold:{dim}"] = {"result": "insufficient", "reason": "no report for the current classifier"}
            continue
        cand = frozen_values(_classifier_backend(frozen["candidate"]))[field]
        cur = frozen_values(_classifier_backend(baseline))[field]
        if cand is None or cur is None:
            gates[f"frozen_gold:{dim}"] = {"result": "insufficient", "reason": "the report lacks the value"}
            continue
        ok = cand >= cur - FROZEN_GOLD_TOLERANCE
        gates[f"frozen_gold:{dim}"] = {"result": "met" if ok else "missed", "candidate": cand, "current": cur,
                                       "tolerance": FROZEN_GOLD_TOLERANCE}
    results = Counter(g["result"] for g in gates.values())
    status = "failed" if results["missed"] else ("passed" if results["met"] else "insufficient")
    return gates, status


def _classifier_backend(report: dict) -> dict:
    return ((report or {}).get("backends") or {}).get("classifier") or {}


def _promoted_frozen(session: Session, provider: str) -> dict | None:
    row = session.scalar(select(HarnessClassifierRelease).where(
        HarnessClassifierRelease.provider == provider, HarnessClassifierRelease.status == "promoted"))
    return ((row.frozen_gold or {}).get("candidate")) if row else None


# ------------------------------------------------------------------ promotion and rollback
def affected_routers(session: Session, provider: str) -> list[str]:
    out = []
    for agent in session.scalars(select(Agent)):  # hosted and external routers alike
        models = router_models(session, agent)
        if models is not None and _provider_name(models.classifier) == provider:
            out.append(agent.name)
    return sorted(out)


def _with_thresholds(cat: TaskCatalog, thresholds: dict[str, float]) -> dict:
    doc = cat.normalized()
    for s in doc.get("signals") or []:
        if s.get("head") in thresholds:
            s["min_confidence"] = thresholds[s["head"]]
    return doc


def _save_thresholds(session: Session, cat: TaskCatalog, name: str, thresholds: dict, actor: str):
    """Saves the catalog with new thresholds through the catalog's impact check. Thresholds cannot change which kinds
    are routable, so an impact the current catalog already has (a router stranded before this change) is accepted;
    anything new is refused."""
    try:
        return save_catalog(session, name, _with_thresholds(cat, thresholds), actor=actor)
    except CatalogImpact as exc:
        if exc.impact != impact_report(session, cat):
            raise
        return save_catalog(session, name, _with_thresholds(cat, thresholds), actor=actor, accept_impact=True)


def _thresholds(cat: TaskCatalog) -> dict[str, float]:
    return {m.head: m.min_confidence for m in cat.signals if m.min_confidence is not None}


def promote(session: Session, release: HarnessClassifierRelease, cat: TaskCatalog, catalog_name: str, *,
            thresholds: dict[str, float] | None, actor: str) -> dict:
    """Repoints the production provider and saves the catalog with the confirmed thresholds. The caller commits; any
    failure (for example the catalog's impact check) raises before anything is committed."""
    if release.status != "passed":
        raise ReleaseRejected("not_passed", f"release {release.id} is {release.status}; only a passed release can be "
                              "promoted", 409)
    chosen = {**release.recommended, **(thresholds or {})}
    for head, value in chosen.items():
        if not 0 <= float(value) <= 1:
            raise ReleaseRejected("invalid_threshold", f"{head}: {value} is not in [0, 1]")
    provider = repo.get_provider_by_name(session, release.provider)
    if provider is None:
        raise ReleaseRejected("unknown_provider", f"the production provider '{release.provider}' no longer exists")
    previous = session.scalar(select(HarnessClassifierRelease).where(
        HarnessClassifierRelease.provider == release.provider, HarnessClassifierRelease.status == "promoted"))
    row, _created, _impact = _save_thresholds(session, cat, catalog_name, chosen, actor)
    release.previous_base_url, release.previous_thresholds = provider.base_url, _thresholds(cat)
    release.previous_release_id = previous.id if previous else None
    provider.base_url = release.endpoint
    if previous is not None:
        previous.status = "superseded"
    release.status, release.catalog_version = "promoted", row.version
    release.promoted_by, release.promoted_at = actor, utcnow()
    routers = affected_routers(session, release.provider)
    audit.record(session, actor=actor, action="classifier.promote", target_type="provider", target_id=release.provider,
                 details={"release_id": release.id, "endpoint": release.endpoint, "version": release.version,
                          "thresholds": chosen, "catalog_version": row.version, "routers": routers,
                          "previous_base_url": release.previous_base_url})
    return {"catalog_version": row.version, "thresholds": chosen, "routers": routers}


def rollback(session: Session, provider_name: str, cat: TaskCatalog, catalog_name: str, *, actor: str) -> dict:
    release = session.scalar(select(HarnessClassifierRelease).where(
        HarnessClassifierRelease.provider == provider_name, HarnessClassifierRelease.status == "promoted"))
    if release is None or release.previous_base_url is None:
        raise ReleaseRejected("nothing_to_roll_back", f"no promoted release of '{provider_name}' to roll back", 409)
    provider = repo.get_provider_by_name(session, provider_name)
    row, _created, _impact = _save_thresholds(session, cat, catalog_name, release.previous_thresholds or {}, actor)
    provider.base_url = release.previous_base_url
    release.status = "rolled_back"
    if release.previous_release_id is not None:
        before = session.get(HarnessClassifierRelease, release.previous_release_id)
        if before is not None:
            before.status = "promoted"
    audit.record(session, actor=actor, action="classifier.rollback", target_type="provider", target_id=provider_name,
                 details={"release_id": release.id, "restored_base_url": release.previous_base_url,
                          "thresholds": release.previous_thresholds, "catalog_version": row.version})
    return {"catalog_version": row.version, "base_url": release.previous_base_url,
            "thresholds": release.previous_thresholds}


def out(row: HarnessClassifierRelease) -> dict:
    return {"id": row.id, "agent_id": row.agent_id, "provider": row.provider,
            "candidate_provider": row.candidate_provider, "endpoint": row.endpoint, "version": row.version,
            "training_cutoff": iso_utc(row.training_cutoff), "status": row.status, "gates": row.gates,
            "evaluation": row.evaluation, "recommended": row.recommended, "catalog_version": row.catalog_version,
            "has_frozen_gold": bool((row.frozen_gold or {}).get("candidate")),
            "has_frozen_baseline": bool((row.frozen_gold or {}).get("baseline")),
            "basis": (row.evaluation or {}).get("basis"), "created_by": row.created_by,
            "promoted_by": row.promoted_by, "promoted_at": iso_utc(row.promoted_at)}
