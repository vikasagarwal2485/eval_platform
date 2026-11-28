"""Reference knowledge-base MCP connector (add-config-first-agent-harness, spec `reference-harness-agents`).

One tool, `search(query, top_k=3)`: a deterministic keyword search over the Markdown files in a folder (default:
this package's `corpus/`, or `KB_CORPUS_DIR`). Documents are split into paragraphs; each paragraph is scored by how
many distinct query terms it contains (then by total occurrences), and the best passages are returned with their
source file. No external service, index or model - so the Q&A reference spec runs end to end anywhere.

Registered by `make harness-seed` as the `kb-search` connector:

    python -m harness.connectors.kb_search.server      # (run from the repository root; spawned by the platform)
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from mcp.server.mcpserver import MCPServer

DEFAULT_CORPUS = Path(__file__).resolve().parent / "corpus"
_WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from", "how", "i", "in", "is",
    "it", "my", "of", "on", "or", "the", "to", "what", "when", "where", "which", "who", "why", "with", "you", "your",
}


def corpus_dir() -> Path:
    return Path(os.environ.get("KB_CORPUS_DIR") or DEFAULT_CORPUS)


def terms(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOPWORDS and len(w) > 1]


def passages(folder: Path) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for path in sorted(folder.glob("*.md")):
        for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8")):
            block = block.strip()
            if block and not block.startswith("#"):
                out.append((path.name, block))
    return out


def search_passages(query: str, top_k: int = 3, folder: Path | None = None) -> list[tuple[str, str, int]]:
    wanted = set(terms(query))
    if not wanted:
        return []
    scored = []
    for source, text in passages(folder or corpus_dir()):
        words = terms(text)
        distinct = len(wanted & set(words))
        if distinct:
            scored.append((distinct, sum(words.count(t) for t in wanted), source, text))
    scored.sort(key=lambda s: (-s[0], -s[1], s[2]))
    return [(source, text, distinct) for distinct, _, source, text in scored[: max(1, top_k)]]


def format_results(results: list[tuple[str, str, int]]) -> str:
    if not results:
        return "No matching passages found."
    return "\n\n".join(f"[{source}] {text}" for source, text, _ in results)


server = MCPServer("kb-search")


@server.tool()
def search(query: str, top_k: int = 3) -> str:
    """Search the knowledge base for passages relevant to `query`; returns up to `top_k` passages, each prefixed
    with its source document."""
    return format_results(search_passages(query, top_k))


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
