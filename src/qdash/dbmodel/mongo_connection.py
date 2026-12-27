"""The one place that reads the MongoDB connection settings from the environment.

The API session (``qdash.api.db.session``), the ODM initialization of workers and scripts
(``qdash.dbmodel.initialize``), and the migrations (``qdash.dbmodel.migration.common``) all
connect with :func:`resolve_mongo_connection`, and ``qdash server config`` shows the same
result, so the three can never read the variables differently.

The module imports no driver: it only resolves values, so the diagnostics command can use it
without PyMongo.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

MONGO_HOST_ENV = "MONGO_HOST"
MONGO_PORT_ENV = "MONGO_PORT"
MONGO_DB_NAME_ENV = "MONGO_DB_NAME"
MONGO_USERNAME_ENV = "MONGO_INITDB_ROOT_USERNAME"
MONGO_MAX_POOL_SIZE_ENV = "QDASH_MONGO_MAX_POOL_SIZE"

COMPOSE_MONGO_HOST = "mongo"
"""The Compose service name, the default host; inside the Compose network it is on 27017."""
MONGO_CONTAINER_PORT = 27017
DEFAULT_MONGO_DB_NAME = "qdash"


@dataclass(frozen=True)
class MongoConnectionConfig:
    """Where and how to connect to MongoDB; ``repr`` hides the password."""

    host: str
    port: int
    db_name: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    max_pool_size: int | None = None
    """``QDASH_MONGO_MAX_POOL_SIZE``; None keeps the driver's default pool."""


def parse_max_pool_size(raw: str | None) -> int | None:
    """``raw`` as a connection pool cap, or None when it is unset or blank.

    Raises:
        ValueError: If ``raw`` is not a base-10 integer of at least 1.
    """
    if raw is None or raw.strip() == "":
        return None
    text = raw.strip()
    value = int(text) if text.isascii() and text.isdecimal() else 0
    if value < 1:
        msg = f"{MONGO_MAX_POOL_SIZE_ENV} must be an integer of at least 1, got {raw!r}"
        raise ValueError(msg)
    return value


def resolve_mongo_max_pool_size(environ: Mapping[str, str] | None = None) -> int | None:
    """Return the client's connection pool cap from ``QDASH_MONGO_MAX_POOL_SIZE``.

    Every Dask worker process opens its own client, so many workers with PyMongo's
    default pool of 100 can exhaust MongoDB's connections. An unset or blank variable
    keeps PyMongo's default.

    Raises:
        ValueError: If the variable is not a base-10 integer of at least 1.
    """
    env = os.environ if environ is None else environ
    return parse_max_pool_size(env.get(MONGO_MAX_POOL_SIZE_ENV))


def resolve_mongo_port(host: str, environ: Mapping[str, str] | None = None) -> int:
    """The port for ``host``: 27017 for the Compose service, else ``MONGO_PORT`` (27017).

    ``MONGO_PORT`` is the host-side port mapping of Compose; inside the Compose network
    MongoDB always listens on 27017. Raises :class:`ValueError` for a non-integer port.
    """
    if host == COMPOSE_MONGO_HOST:
        return MONGO_CONTAINER_PORT
    env = os.environ if environ is None else environ
    return int(env.get(MONGO_PORT_ENV, str(MONGO_CONTAINER_PORT)))


def resolve_mongo_db_name(environ: Mapping[str, str] | None = None) -> str:
    """``MONGO_DB_NAME``, ``qdash`` when unset; reads nothing else."""
    env = os.environ if environ is None else environ
    return env.get(MONGO_DB_NAME_ENV, DEFAULT_MONGO_DB_NAME)


def resolve_mongo_connection(
    environ: Mapping[str, str] | None = None, *, read_pool_size: bool = True
) -> MongoConnectionConfig:
    """The MongoDB connection the environment (or ``environ``) names.

    ``MONGO_HOST`` defaults to ``mongo``, ``MONGO_DB_NAME`` to ``qdash``, and the port
    follows :func:`resolve_mongo_port`. ``read_pool_size=False`` leaves ``max_pool_size``
    None without reading ``QDASH_MONGO_MAX_POOL_SIZE``, for callers that set their own pool.

    Raises:
        ValueError: If ``MONGO_PORT`` or ``QDASH_MONGO_MAX_POOL_SIZE`` is invalid.
    """
    env = os.environ if environ is None else environ
    host = env.get(MONGO_HOST_ENV, COMPOSE_MONGO_HOST)
    return MongoConnectionConfig(
        host=host,
        port=resolve_mongo_port(host, env),
        db_name=resolve_mongo_db_name(env),
        username=env.get(MONGO_USERNAME_ENV),
        password=env.get("MONGO_INITDB_ROOT_PASSWORD"),
        max_pool_size=resolve_mongo_max_pool_size(env) if read_pool_size else None,
    )
