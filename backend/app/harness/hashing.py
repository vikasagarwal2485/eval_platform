"""Content hashing of specs and policy documents (spec `agent-harness-spec`, "Specs have a stable content hash").

The hash is SHA-256 over the canonical JSON of the *normalised* document - parsed, defaults filled in, keys
sorted, no insignificant whitespace - so formatting, key order, the choice of YAML or JSON, and spelling a default
out versus omitting it never change it.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(doc: Any) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(doc: Any) -> str:
    return hashlib.sha256(canonical_json(doc).encode("utf-8")).hexdigest()
