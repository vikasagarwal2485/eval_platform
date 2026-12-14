"""The classifier improvement loop (openspec change `add-classifier-improvement-loop`; specs
`classifier-improvement-loop`, `classifier-release`).

    router      what a catalog router's loop works with: its custom-kind classifier, its chat-model labeller (the
                shadow) and routing model, read from the active revision
    labeller    uploaded routing-evaluation reports that qualify a labeller model (design.md D9)
    config      enabling a router's loop, with every precondition, and its settings
    compare     each live routed turn's classifier answer against the labeller's (D2, D8)
    review      the review queue, fresh gold and the training/gold exports (D5-D7)
    health      the scheduled health report and its findings
    release     candidate classifiers: evaluation, gates, promotion and rollback (D11, D12)
    worker      the background worker that collects and reports on schedule (D4)
"""
