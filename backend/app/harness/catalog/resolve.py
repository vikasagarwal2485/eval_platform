"""Route resolution from a task catalog (spec `agent-harness-catalog-routing`, "Routes are resolved from the catalog in a
fixed order"; design.md D7), and the kind-coverage check shared by router validation and the catalog impact report.

Resolution is a pure function of (catalog, normalised signal, the router's `kind_map`): which classifier produced
the signal never matters - the property that keeps routing consistent across routers.
"""

from __future__ import annotations

from typing import Any

from app.harness.catalog.model import TaskCatalog


def coverage_issues(cat: TaskCatalog, kind_map: dict[str, str], target_kinds: dict[str, list[str]]) -> list[str]:
    """Messages for every kind the catalog can route to that this router cannot hand off: after `kind_map`, each kind
    needs exactly one hosted target of that kind (or the mapping is `error`)."""
    out: list[str] = []
    for kind in sorted(cat.kinds()):
        routed = kind_map.get(kind, kind)
        if routed == "error":
            continue
        names = target_kinds.get(routed, [])
        via = f" (mapped from '{kind}')" if routed != kind else ""
        if not names:
            out.append(f"the catalog can route to kind '{routed}'{via}, but no hosted hand-off target has that kind - "
                       f"add one, or map '{kind}' in driver.kind_map to a kind this router has, or to 'error'")
        elif len(names) > 1:
            out.append(f"kind '{routed}'{via} must resolve to exactly one hand-off target (found: {', '.join(names)})")
    return out


def resolve(cat: TaskCatalog, signal: dict[str, Any], kind_map: dict[str, str]) -> dict[str, Any]:
    """The decision for a normalised signal: guards in catalog order, then the intent's kind (with an override by
    band), translated by `kind_map`; the catalog default (`error`) for an unknown intent or an `error` mapping."""
    guards = signal.get("guards") or {}
    for guard in cat.guards:
        if (guards.get(guard.id) or {}).get("triggered"):
            return {"action": "short_circuit", "guard": guard.id, "response": guard.response}
    intent = (signal.get("intent") or {}).get("value")
    difficulty = (signal.get("difficulty") or {}).get("value")
    band = cat.band_of(difficulty) if difficulty is not None else None
    domain = (signal.get("domain") or {}).get("value")
    base = {"intent": intent, "domain": domain, "band": band, "difficulty": difficulty}
    if intent not in cat.intents:
        return {"action": cat.default.action, "reason": "unknown_intent", **base}
    catalog_kind = cat.kind_for(intent, band) if band is not None else cat.intents[intent].target_kind
    routed_kind = kind_map.get(catalog_kind, catalog_kind)
    if routed_kind == "error":
        return {"action": cat.default.action, "reason": "kind_mapped_to_error", "catalog_kind": catalog_kind, **base}
    return {"action": "handoff", "catalog_kind": catalog_kind, "routed_kind": routed_kind, **base}
