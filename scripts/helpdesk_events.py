"""Reports what happened to a human hand-off, as the helpdesk would (add-human-handoff-ledger task 5.3).

    python scripts/helpdesk_events.py --platform-url http://localhost:8000 --token <destination token> \
        --ticket HD-3                # picked_up, then resolved
    python scripts/helpdesk_events.py ... --handoff <id> --event shared_onward --recipient-category processor \
        --types email
    python scripts/helpdesk_events.py ... --ticket HD-3 --reply "We've refunded the duplicate charge."
                                     # picked_up, then the person's reply to the customer

The destination token comes from Org baseline -> Human hand-off destinations -> Rotate token. A ticket number is
looked up in the reference helpdesk's SQLite file to find its hand-off id.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--platform-url", default="http://localhost:8000")
    p.add_argument("--token", required=True, help="The destination's outcome-reporting token")
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("--handoff", help="The hand-off id")
    target.add_argument("--ticket", help="A reference helpdesk ticket, HD-<n>")
    p.add_argument("--event", action="append", dest="events",
                   help="Event type (repeatable; default: picked_up then resolved)")
    p.add_argument("--recipient-category", choices=["internal_team", "processor", "third_party", "authority"])
    p.add_argument("--types", nargs="*", default=[], help="Personal-data types shared onward")
    p.add_argument("--note", default=None)
    p.add_argument("--run-id", default=None,
                   help="The run that raised the hand-off (from the ticket when --ticket is given); a reply needs it")
    p.add_argument("--reply", default=None, metavar="MESSAGE",
                   help="Answer the customer: posted last as a `replied` event, which joins their conversation")
    args = p.parse_args(argv)

    handoff_id, ref, run_id = args.handoff, args.ticket, args.run_id
    if ref:
        from harness.connectors.helpdesk.server import find

        ticket = find(ref)
        if ticket is None:
            p.error(f"no ticket {ref}")
        handoff_id = ticket["handoff_id"]
        run_id = run_id or ticket.get("run_id")  # the run id the hand-off was delivered with
    url = f"{args.platform_url.rstrip('/')}/api/control/v1/handoffs/{handoff_id}/events"
    events = list(args.events or (["picked_up"] if args.reply else ["picked_up", "resolved"]))
    if args.reply:
        events.append("replied")
    for event in events:
        body = {"type": event, "external_ref": ref, "note": args.note, "run_id": run_id}
        if event == "replied":
            body.update(message=args.reply, note=None)
        if event == "shared_onward":
            body.update(recipient_category=args.recipient_category, types=args.types)
        r = httpx.post(url, json={k: v for k, v in body.items() if v not in (None, [])},
                       headers={"Authorization": f"Bearer {args.token}"}, timeout=30)
        print(f"{event}: {r.status_code} {r.text}")
        if r.status_code >= 400:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
