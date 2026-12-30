"""The QM target planner for Workflow Core V2 steps.

``qdash_qm.plugin`` registers it by name without importing this package.
"""

from qdash_qm.schedulers.cluster import QMTargetPlanner

__all__ = ["QMTargetPlanner"]
