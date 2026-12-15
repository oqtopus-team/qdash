"""Tests for qdash_qubex.backend.labels module."""

from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest

from qdash.plugin_sdk import get_services
from qdash.plugin_sdk.qubit import DEFAULT_NUM_QUBITS
from qdash.plugin_sdk.runtime import install_services
from qdash_qubex.backend.labels import _get_chip_size, qid_to_label_from_chip


@pytest.fixture
def chip_size() -> Iterator[MagicMock]:
    """Replace the installed services' chip size lookup; restores the services afterwards."""
    services = get_services()
    lookup = MagicMock()
    fake = MagicMock(wraps=services)
    fake.chip_size = lookup
    install_services(fake)
    yield lookup
    install_services(services)


class TestQidToLabelFromChip:
    """Tests for qid_to_label_from_chip function."""

    def setup_method(self) -> None:
        """Clear lru_cache before each test."""
        _get_chip_size.cache_clear()

    def test_64q_chip(self, chip_size: MagicMock) -> None:
        chip_size.return_value = 64
        assert qid_to_label_from_chip("16", project_id="p1", chip_id="64Q") == "Q16"

    def test_144q_chip(self, chip_size: MagicMock) -> None:
        chip_size.return_value = 144
        assert qid_to_label_from_chip("16", project_id="p1", chip_id="144Q") == "Q016"

    def test_coupling_qid(self, chip_size: MagicMock) -> None:
        chip_size.return_value = 64
        assert qid_to_label_from_chip("16-22", project_id="p1", chip_id="64Q") == "Q16-Q22"

    def test_coupling_qid_144q(self, chip_size: MagicMock) -> None:
        chip_size.return_value = 144
        assert qid_to_label_from_chip("5-16", project_id="p1", chip_id="144Q") == "Q005-Q016"

    def test_chip_not_found_defaults(self, chip_size: MagicMock) -> None:
        chip_size.return_value = None
        result = qid_to_label_from_chip("5", project_id="p1", chip_id="unknown")
        assert result == "Q05"  # defaults to 64 qubits -> 2-digit padding

    def test_cache_avoids_repeated_db_calls(self, chip_size: MagicMock) -> None:
        chip_size.return_value = 64

        qid_to_label_from_chip("0", project_id="p1", chip_id="64Q")
        qid_to_label_from_chip("1", project_id="p1", chip_id="64Q")
        qid_to_label_from_chip("2", project_id="p1", chip_id="64Q")

        # DB should be called only once due to caching
        assert chip_size.call_count == 1


class TestGetChipSize:
    """Tests for _get_chip_size function."""

    def setup_method(self) -> None:
        _get_chip_size.cache_clear()

    def test_returns_chip_size(self, chip_size: MagicMock) -> None:
        chip_size.return_value = 144
        assert _get_chip_size("p1", "144Q") == 144

    def test_returns_default_when_not_found(self, chip_size: MagicMock) -> None:
        chip_size.return_value = None
        assert _get_chip_size("p1", "missing") == DEFAULT_NUM_QUBITS
