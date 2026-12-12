"""MongoDB pipeline stages shared by the metric aggregations of several repositories."""

import math
from typing import Any, Final

__all__ = ["FINITE_METRIC_VALUE_STAGE"]

FINITE_METRIC_VALUE_STAGE: Final[dict[str, Any]] = {
    "$match": {
        "$expr": {
            "$and": [
                {"$isNumber": "$metrics.v.value"},
                {"$gt": ["$metrics.v.value", -math.inf]},
                {"$lt": ["$metrics.v.value", math.inf]},
            ]
        }
    }
}
"""Keep unwound ``metrics`` entries whose value is a scalar, finite number.

MongoDB sorts an array by its extreme element and ``$avg`` skips arrays, so an array would
win a ``$sort``/``$first`` or miscount a bucket. NaN and infinities would likewise win a sort
or poison an average as if they were measurements; ``None`` stays a missing value.
"""
