"""Create the worker's Prefect process work pool if it does not exist.

The pool is ``user-flows-pool`` unless ``--pool`` or ``QDASH_WORK_POOL`` names another, such
as the ``work_pool`` a backend sets in ``config/app/plugins.yaml``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from logging import getLogger

from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import WorkPoolCreate

from qdash.common.work_pools import DEFAULT_WORK_POOL, is_valid_work_pool_name

logger = getLogger(__name__)

WORK_POOL_NAME = DEFAULT_WORK_POOL
"""The default pool, which serves every backend without a ``work_pool`` of its own."""

WORK_POOL_ENV = "QDASH_WORK_POOL"
"""Environment variable naming the pool a worker serves."""


def resolve_work_pool(work_pool: str | None = None) -> str:
    """The pool to serve: ``work_pool``, else ``QDASH_WORK_POOL``, else ``user-flows-pool``.

    Raises:
        ValueError: The name is not a valid work pool name.
    """
    name = work_pool or os.environ.get(WORK_POOL_ENV, "").strip() or WORK_POOL_NAME
    if not is_valid_work_pool_name(name):
        msg = (
            f"Invalid work pool name {name!r}: use 1-63 lowercase letters, digits, hyphens "
            "or underscores, starting with a letter or digit"
        )
        raise ValueError(msg)
    return name


async def setup_work_pool(work_pool_name: str = WORK_POOL_NAME) -> None:
    """Create the process work pool ``work_pool_name`` if it doesn't exist."""
    from prefect.exceptions import ObjectAlreadyExists, ObjectNotFound

    async with get_client() as client:
        try:
            work_pool = await client.read_work_pool(work_pool_name)
            logger.info("Work pool '%s' already exists: %s", work_pool_name, work_pool.id)
        except ObjectNotFound:
            logger.info("Creating work pool '%s'...", work_pool_name)
            try:
                work_pool = await client.create_work_pool(
                    WorkPoolCreate(
                        name=work_pool_name,
                        type="process",
                        description="Work pool for user-defined flows",
                    )
                )
                logger.info("Work pool '%s' created successfully: %s", work_pool_name, work_pool.id)
            except ObjectAlreadyExists:
                # Race condition: another process created it
                logger.info("Work pool '%s' was created by another process", work_pool_name)
        except Exception:
            logger.exception("Error checking/creating work pool")
            raise


def main(argv: list[str] | None = None) -> None:
    """Create the pool named by ``--pool`` or ``QDASH_WORK_POOL``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pool", help=f"Work pool name (default: ${WORK_POOL_ENV} or {WORK_POOL_NAME})"
    )
    args = parser.parse_args(argv)
    asyncio.run(setup_work_pool(resolve_work_pool(args.pool)))


if __name__ == "__main__":
    main()
