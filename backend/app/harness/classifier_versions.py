"""Which bundles a custom-kind classifier answers with (add-classifier-improvement-loop design.md D10).

The llms classifier server lists each head's bundle `version` (sha256 of its files) on `GET /tasks`. A routed run
records one combined version for the heads the catalog reads, so a report or a release can say which classifier
produced a label. Looked up once per endpoint and cached briefly; any failure - an older server without versions, an
unreachable one - means "no version", never a failed turn and never a guessed value.
"""

from __future__ import annotations

import hashlib
import time

import httpx

TTL_S = 300.0
_cache: dict[str, tuple[float, dict[str, str]]] = {}


async def head_versions(base_url: str, *, transport: httpx.AsyncBaseTransport | None = None,
                        timeout_s: float = 5.0) -> dict[str, str]:
    """head -> version for every head that reports one; {} when the endpoint reports none."""
    base_url = base_url.rstrip("/")
    hit = _cache.get(base_url)
    if hit is not None and time.monotonic() - hit[0] < TTL_S:
        return hit[1]
    versions: dict[str, str] = {}
    try:
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
            resp = await client.get(f"{base_url}/tasks")
            if resp.status_code == 200:
                for task in resp.json().get("tasks") or []:
                    if isinstance(task, dict) and task.get("task") and isinstance(task.get("version"), str):
                        versions[task["task"]] = task["version"]
    except (httpx.HTTPError, ValueError, AttributeError):
        versions = {}
    _cache[base_url] = (time.monotonic(), versions)
    return versions


def combined(versions: dict[str, str], heads: list[str]) -> str | None:
    """One version for the heads a catalog reads: `sha256:` over `head=version` lines, or None when any of them
    reports none (a partial version would claim more than is known)."""
    if not heads or any(h not in versions for h in heads):
        return None
    digest = hashlib.sha256("\n".join(f"{h}={versions[h]}" for h in sorted(heads)).encode())
    return f"sha256:{digest.hexdigest()}"


def clear_cache() -> None:
    _cache.clear()
