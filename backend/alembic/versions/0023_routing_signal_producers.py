"""routing signal producers (add-harness-task-catalog, design.md D15)

Converts each catalog-routed run's recorded `routing_signal` from the earlier `source` labels (`classifier`,
`routing_llm`, `heuristic`) to producers (`method`, `model`, `step`), for the signal and its shadow:
`classifier` with a custom-kind classifier -> classifier_head; with a chat-model classifier -> llm_classification
(llm_estimate for difficulty); `routing_llm` -> llm_estimate at step `complete`; `heuristic` stays heuristic. Data only;
downgrade maps producers back to sources.

Revision ID: 0023
Revises: 0022
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

_DIMS = ("intent", "domain", "difficulty")


def _custom_kind(conn, ref: str | None) -> bool:
    if not ref or not ref.startswith("@") or "/" not in ref:
        return False
    name = ref[1:].split("/", 1)[0]
    kind = conn.execute(sa.text("SELECT kind FROM provider WHERE name = :n"), {"n": name}).scalar()
    return kind == "custom"


def _producer(source, dim: str, classifier: str | None, custom: bool):
    if source == "classifier":
        if custom:
            return {"method": "classifier_head", "step": "classify", "model": classifier}
        method = "llm_estimate" if dim == "difficulty" else "llm_classification"
        return {"method": method, "step": "classify", "model": classifier}
    if source == "routing_llm":
        return {"method": "llm_estimate", "step": "complete"}
    if source == "heuristic":
        return {"method": "heuristic", "step": "fallback"}
    return None


def _source(producer) -> str | None:
    if not producer:
        return None
    method, step = producer.get("method"), producer.get("step")
    if method in ("classifier_head", "llm_classification"):
        return "classifier"
    if method == "llm_estimate":
        return "routing_llm" if step == "complete" else "classifier"
    if method == "heuristic":
        return "heuristic"
    return None


def _convert(sig: dict | None, classifier: str | None, custom: bool, *, up: bool) -> None:
    if not isinstance(sig, dict):
        return
    entries = [(dim, sig.get(dim)) for dim in _DIMS]
    entries += [("guard", g) for g in (sig.get("guards") or {}).values()]
    for dim, entry in entries:
        if not isinstance(entry, dict):
            continue
        if up and "source" in entry:
            entry["producer"] = _producer(entry.pop("source"), dim, classifier, custom)
        elif not up and "producer" in entry:
            entry["source"] = _source(entry.pop("producer"))
    if up:
        sig.setdefault("discarded", [])
    if not up:
        sig.pop("difficulty_candidates", None)


def _migrate(up: bool) -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, routing_signal FROM harness_run WHERE routing_signal IS NOT NULL")).all()
    for run_id, raw in rows:
        rec = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(rec, dict):
            continue
        classifier = rec.get("classifier")
        _convert(rec.get("signal"), classifier, _custom_kind(conn, classifier), up=up)
        shadow = rec.get("shadow") or {}
        _convert(shadow.get("signal"), shadow.get("classifier"), _custom_kind(conn, shadow.get("classifier")), up=up)
        conn.execute(sa.text("UPDATE harness_run SET routing_signal = :s WHERE id = :i"),
                     {"s": json.dumps(rec), "i": run_id})


def upgrade() -> None:
    _migrate(up=True)


def downgrade() -> None:
    _migrate(up=False)
