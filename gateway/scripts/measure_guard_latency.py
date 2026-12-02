"""Measures the control guard's added latency per external call (add-shared-control-plane task 3.3).

Runs the guard's own pre-call hook - the decision round trip to the platform that every external call now pays -
N times against the running backend, for a registered external agent, and prints the p50 / p95 / max in
milliseconds. It never calls a model: only the decision is timed.

    EVAL_CONTROL_URL=http://127.0.0.1:8000 EVAL_CONTROL_TOKEN=<token> \\
        gateway/.venv/bin/python gateway/scripts/measure_guard_latency.py --agent-id 3 --group my-bot__default
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from control_guard import ControlGuard  # noqa: E402


async def measure(agent_id: int, group: str, n: int) -> list[float]:
    guard = ControlGuard()
    key = SimpleNamespace(metadata={"agent_id": agent_id, "runtime": "external"}, key_alias="latency-probe",
                          user_role="internal_user")
    samples = []
    for i in range(n):
        data = {"model": group, "messages": [{"role": "user", "content": f"latency probe {i}: capital of Finland?"}],
                "proxy_server_request": {"headers": {"x-eval-turn-id": f"latency-probe-{i}"}}}
        t0 = time.perf_counter()
        try:
            await guard.async_pre_call_hook(key, None, data, "acompletion")
        except Exception as exc:  # noqa: BLE001 - a refusal is still a decision; time it the same way
            if getattr(exc, "status_code", None) not in (403,):
                raise
        samples.append((time.perf_counter() - t0) * 1000)
    return samples


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--agent-id", type=int, required=True)
    p.add_argument("--group", required=True, help="One of the agent's own gateway groups, e.g. my-bot__default")
    p.add_argument("-n", type=int, default=200)
    args = p.parse_args()
    samples = sorted(asyncio.run(measure(args.agent_id, args.group, args.n)))
    p95 = samples[max(0, int(round(0.95 * len(samples))) - 1)]
    print(f"n={len(samples)} p50={statistics.median(samples):.1f}ms p95={p95:.1f}ms max={samples[-1]:.1f}ms")


if __name__ == "__main__":
    main()
