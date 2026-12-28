"""MongoDB implementation of Provenance repositories.

This package provides concrete MongoDB implementations for provenance
data persistence and querying operations.

Key features:
- Parameter version tracking (:mod:`.parameter_version`)
- Provenance relation management, lineage and impact graph traversal, and
  execution comparison (:mod:`.relation`)
- Activity records (:mod:`.activity`)
"""

from qdash.dbmodel.provenance.provenance import ProvenanceRelationType
from qdash.repository.provenance.activity import MongoActivityRepository
from qdash.repository.provenance.parameter_version import (
    MongoParameterVersionRepository,
    ParameterVersionEntity,
    parameter_version_entity_id,
)
from qdash.repository.provenance.relation import MongoProvenanceRelationRepository
from qdash.repository.provenance_types import (
    LineageEdge,
    LineageGraph,
    LineageNode,
    ParameterDiff,
)

__all__ = [
    "LineageEdge",
    "LineageGraph",
    "LineageNode",
    "MongoActivityRepository",
    "MongoParameterVersionRepository",
    "MongoProvenanceRelationRepository",
    "ParameterDiff",
    "ParameterVersionEntity",
    "ProvenanceRelationType",
    "parameter_version_entity_id",
]
