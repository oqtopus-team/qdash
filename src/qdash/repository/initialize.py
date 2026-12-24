"""Connect the persistence layer before repositories are used.

Workflow and agent code calls :func:`initialize_repository` instead of reaching into
``qdash.dbmodel`` so the storage backend stays an implementation detail of this package.
"""

from qdash.dbmodel import initialize as _dbmodel_initialize


def initialize_repository() -> None:
    """Connect to MongoDB and register the document models once per process.

    Repeated calls are no-ops, and the call is skipped under ``ENV=test`` where tests
    install their own database.
    """
    _dbmodel_initialize.initialize()
