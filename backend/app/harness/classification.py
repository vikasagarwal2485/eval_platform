"""Moved to `app.control.classification` (add-shared-control-plane D2); kept as a re-export."""

from app.control.classification import (  # noqa: F401
    LEVELS,
    RequestClassification,
    classify_level,
    classify_request,
    rank,
    strictest,
    tags_allowed,
)
