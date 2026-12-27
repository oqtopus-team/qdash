"""Tests for shared one-qubit strategy helpers."""

from types import SimpleNamespace
from typing import Any

import pytest

from qdash.workflow.service._internal.execution import one_qubit_strategy


@pytest.mark.parametrize(
    "strategy_cls",
    [
        one_qubit_strategy.OneQubitParallelByMuxStrategy,
        one_qubit_strategy.OneQubitParallelByRoundStrategy,
        one_qubit_strategy.OneQubitSequentialStrategy,
        one_qubit_strategy.OneQubitSimultaneousSpectroscopyStrategy,
    ],
)
def test_scheduler_uses_chip_wiring_and_session_mux_mapping(
    monkeypatch: pytest.MonkeyPatch, strategy_cls: type[one_qubit_strategy.OneQubitStrategy]
) -> None:
    built: list[dict[str, Any]] = []
    monkeypatch.setattr(
        one_qubit_strategy, "OneQubitScheduler", lambda **kwargs: built.append(kwargs)
    )
    mapping = object()
    session: Any = SimpleNamespace(chip_id="chip-1", backend_name="custom", mux_mapping=mapping)

    strategy_cls()._scheduler(session)

    assert built == [
        {
            "chip_id": "chip-1",
            "mux_mapping": mapping,
            "backend_name": "custom",
        }
    ]
