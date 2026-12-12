"""Work pool names and the per-pool names of system deployments."""

from __future__ import annotations

import pytest

from qdash.common.work_pools import (
    DEFAULT_WORK_POOL,
    is_valid_work_pool_name,
    system_deployment_name,
)


@pytest.mark.parametrize("name", ["user-flows-pool", "lab_a", "0pool", "a" * 63])
def test_valid_work_pool_names(name: str) -> None:
    assert is_valid_work_pool_name(name)


@pytest.mark.parametrize("name", ["", "Lab", "lab pool", " lab", "lab\n", "_lab", "a/b", "a" * 64])
def test_invalid_work_pool_names(name: str) -> None:
    assert not is_valid_work_pool_name(name)


def test_the_default_pool_keeps_the_plain_deployment_name() -> None:
    name = "single-task-executor/system-single-task"

    assert system_deployment_name(name, DEFAULT_WORK_POOL) == name


def test_another_pool_suffixes_the_deployment_name() -> None:
    assert system_deployment_name("system-single-task", "lab-pool") == (
        "system-single-task--lab-pool"
    )
    assert system_deployment_name("single-task-executor/system-single-task", "lab-pool") == (
        "single-task-executor/system-single-task--lab-pool"
    )
