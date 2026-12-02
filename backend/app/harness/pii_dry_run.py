"""What a proposed `pii` policy would reclassify, before it is put in the org baseline (add-pii-entity-detection,
design.md Migration step 2).

Replays the last N days of recorded turn inputs (hosted and external) against the proposed policy and reports, per
agent, how many turns it would match and with which personal-data types. It reads only; nothing is changed. The
report holds counts and type names - never a turn's text or a detected value.

    backend/.venv/bin/python -m app.harness.pii_dry_run --types email,phone,card,ip,national_id,person,address
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.harness.policies.builtin import find_pii
from app.harness.policies.entities import DetectionFailed
from app.models import Agent, AgentTurn, utcnow


def dry_run(session: Session, types: list[str], *, days: int = 7) -> dict[str, Any]:
    """`{"days", "types", "turns", "matched", "failed", "agents": [{"agent", "runtime", "classification", "turns",
    "matched", "failed", "by_type"}]}`, agents sorted by most matched."""
    since = utcnow() - timedelta(days=days)
    rows = session.execute(
        select(Agent.name, Agent.runtime, Agent.data_classification, AgentTurn.input)
        .join(AgentTurn, AgentTurn.agent_id == Agent.id)
        .where(AgentTurn.started_at >= since)).all()
    per: dict[str, dict[str, Any]] = defaultdict(lambda: {"turns": 0, "matched": 0, "failed": 0, "by_type": Counter()})
    meta: dict[str, tuple] = {}
    for name, runtime, level, text in rows:
        a = per[name]
        meta[name] = (runtime or "external", level)
        a["turns"] += 1
        try:
            counts = find_pii(text or "", types)[1]
        except DetectionFailed:
            a["failed"] += 1
            continue
        if counts:
            a["matched"] += 1
            a["by_type"].update(counts.keys())
    agents = [{"agent": n, "runtime": meta[n][0],
               "classification": meta[n][1] if meta[n][0] != "hosted" else "(from its spec)",
               "turns": a["turns"], "matched": a["matched"], "failed": a["failed"],
               "by_type": dict(sorted(a["by_type"].items()))}
              for n, a in per.items()]
    agents.sort(key=lambda x: (-x["matched"], x["agent"]))
    return {"days": days, "types": types, "turns": sum(a["turns"] for a in agents),
            "matched": sum(a["matched"] for a in agents), "failed": sum(a["failed"] for a in agents), "agents": agents}


def format_report(report: dict[str, Any]) -> str:
    lines = [f"pii dry run: types={','.join(report['types'])}, last {report['days']} days - "
             f"{report['matched']} of {report['turns']} turns would match"
             + (f" ({report['failed']} could not be checked and would count as personal data)" if report["failed"]
                else "")]
    for a in report["agents"]:
        types = ", ".join(f"{t}: {n}" for t, n in a["by_type"].items()) or "-"
        lines.append(f"  {a['agent']} [{a['runtime']}, {a['classification']}]: {a['matched']}/{a['turns']} "
                     f"({types})" + (f", {a['failed']} unchecked" if a["failed"] else ""))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    from app.config import load_settings
    from app.db import make_engine, make_session_factory
    from app.harness.policies import entities

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--types", default="email,phone,card,ip,national_id,person,address",
                   help="The proposed pii policy's types, comma-separated")
    p.add_argument("--days", type=int, default=7)
    args = p.parse_args(argv)
    types = [t.strip() for t in args.types.split(",") if t.strip()]
    if {"person", "address"} & set(types) and not entities.warm():
        raise SystemExit(entities.unavailable_reason())
    factory = make_session_factory(make_engine(load_settings().db_url))
    with factory() as session:
        print(format_report(dry_run(session, types, days=args.days)))


if __name__ == "__main__":
    main()
