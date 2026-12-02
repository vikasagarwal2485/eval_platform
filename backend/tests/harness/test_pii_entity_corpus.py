"""add-pii-entity-detection tasks 4.1-4.2: the detector's quality bar on the labeled corpus, and its latency
(design.md D7). Uses the real model."""

from __future__ import annotations

import statistics
import time
from pathlib import Path

import pytest
import yaml

from app.harness.policies import entities as E

CORPUS = yaml.safe_load((Path(__file__).parent / "fixtures" / "pii_entities.yaml").read_text())
BARS = {"person": (0.90, 0.90), "address": (0.90, 0.95)}  # (recall, precision)


def score(cases: list[dict]) -> tuple[dict, list]:
    """Entity-level counts per kind (a prediction matches a labeled span it overlaps or contains), and every
    detection in a must-not-match case."""
    stats = {k: {"tp": 0, "fp": 0, "fn": 0} for k in E.KINDS}
    hits = []
    for case in cases:
        text = case["text"]
        pred = E.find(text, list(E.KINDS))
        if case.get("must_not_match") and pred:
            hits.append((text, [(text[p.start:p.end], p.kind) for p in pred]))
        for kind in E.KINDS:
            gold = case.get(kind) or []
            found = [text[p.start:p.end] for p in pred if p.kind == kind]
            for g in gold:
                stats[kind]["tp" if any(g in f or f in g for f in found) else "fn"] += 1
            stats[kind]["fp"] += sum(1 for f in found if not any(g in f or f in g for g in gold))
    return stats, hits


@pytest.mark.parametrize("split", ["cases", "held_out"])
def test_the_detector_meets_the_quality_bar(split):
    stats, hits = score(CORPUS[split])
    assert hits == [], f"must-not-match cases matched: {hits}"
    for kind, (min_recall, min_precision) in BARS.items():
        s = stats[kind]
        recall = s["tp"] / max(1, s["tp"] + s["fn"])
        precision = s["tp"] / max(1, s["tp"] + s["fp"])
        assert recall >= min_recall and precision >= min_precision, (split, kind, s, recall, precision)


def test_the_corpus_is_big_enough_to_mean_something():
    total = len(CORPUS["cases"]) + len(CORPUS["held_out"])
    assert total >= 150
    assert sum(1 for c in CORPUS["cases"] + CORPUS["held_out"] if c.get("must_not_match")) >= 50


def test_detection_latency():
    """p95 <= 25 ms for a 1 000-character support message (D7); the figure is recorded in harness/README.md."""
    E.warm()
    base = ("Hi, I'm Alberto. I got charged twice on invoice ABC-202611 and was not refunded. My address is "
            "221B Baker Street, London NW1 6XE. ")
    text = (base * 10)[:1000]
    for _ in range(5):
        E.find(text, list(E.KINDS))  # warm caches
    samples = []
    for _ in range(50):
        t0 = time.perf_counter()
        E.find(text, list(E.KINDS))
        samples.append((time.perf_counter() - t0) * 1000)
    samples.sort()
    p95 = samples[int(0.95 * len(samples)) - 1]
    print(f"pii entity detection, 1000 chars: p50={statistics.median(samples):.1f}ms p95={p95:.1f}ms")
    assert p95 <= 25, f"p95 {p95:.1f} ms"
