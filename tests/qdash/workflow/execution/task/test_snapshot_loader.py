"""Tests for SnapshotParameterLoader."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from qdash.datamodel.task_invocation import TaskInvocation
from qdash.workflow.execution.task.inputs.snapshot_loader import (
    DEFAULT_SNAPSHOT_LIMIT,
    SnapshotAmbiguityError,
    SnapshotParameterLoader,
)

_Record = tuple[TaskInvocation | None, dict[str, Any], dict[str, Any]]
_CacheType = dict[tuple[str, str], list[_Record]]


def _invocation(call_id: str, step_id: str = "coherence") -> TaskInvocation:
    return TaskInvocation(step_id=step_id, call_id=call_id, plan_digest="plan-1")


class TestSnapshotParameterLoaderInit:
    """Test SnapshotParameterLoader initialization."""

    def test_exempt_catalog_task_never_restores_history(self) -> None:
        loader = SnapshotParameterLoader(
            source_execution_id=None,
            source_task_id="source-result",
            project_id="proj-1",
            snapshot_exempt_tasks={"CheckRabi"},
        )
        with patch.object(loader, "_load") as load:
            assert loader.get_snapshot("CheckRabi", "0") is None
            load.assert_not_called()
        assert loader.requires_snapshot("CheckRabi") is False

    def test_init_defaults(self) -> None:
        loader = SnapshotParameterLoader(
            source_execution_id="exec-001",
            project_id="proj-1",
        )
        assert loader._source_execution_id == "exec-001"
        assert loader._source_task_id is None
        assert loader._project_id == "proj-1"
        assert loader._limit == DEFAULT_SNAPSHOT_LIMIT
        assert loader._cache is None
        assert loader.has_snapshot_source is True

    def test_loader_without_source_has_no_snapshot_source(self) -> None:
        loader = SnapshotParameterLoader(source_execution_id=None, project_id="proj-1")

        assert loader.has_snapshot_source is False

    def test_init_with_custom_limit(self) -> None:
        loader = SnapshotParameterLoader(
            source_execution_id="exec-001",
            project_id="proj-1",
            limit=500,
        )
        assert loader._limit == 500


class TestSnapshotParameterLoaderLoad:
    """Test SnapshotParameterLoader._load method."""

    def _make_doc(
        self,
        name: str,
        qid: str,
        input_params: dict[str, Any],
        run_params: dict[str, Any],
    ) -> MagicMock:
        doc = MagicMock()
        doc.name = name
        doc.qid = qid
        doc.input_parameters = input_params
        doc.run_parameters = run_params
        doc.invocation = None
        return doc

    def test_source_task_id_loads_exact_task(self) -> None:
        """Single-task re-execution uses its stable task result ID."""
        doc = self._make_doc("CheckRabi", "0", {"freq": {"value": 5.0}}, {"shots": {"value": 1024}})
        doc.invocation = _invocation("rabi_first")
        repo = MagicMock()
        repo.find_by_task_id.return_value = doc

        loader = SnapshotParameterLoader(
            source_execution_id="exec-001",
            project_id="proj-1",
            source_task_id="task-001",
            repository=repo,
        )

        assert loader.get_snapshot("CheckRabi", "0") == (
            {"freq": {"value": 5.0}},
            {"shots": {"value": 1024}},
        )
        repo.find_by_task_id.assert_called_once_with(project_id="proj-1", task_id="task-001")
        repo.list_by_execution.assert_not_called()

    def test_no_source_snapshot_skips_database_load(self) -> None:
        """A loader without a source execution or task does not query history."""
        repo = MagicMock()
        loader = SnapshotParameterLoader(
            source_execution_id=None, project_id="proj-1", repository=repo
        )

        assert loader.get_snapshot("CheckRabi", "0") is None
        assert loader._cache == {}
        repo.list_by_execution.assert_not_called()

    def test_load_populates_cache(self) -> None:
        """Test that _load fetches documents and populates the cache."""
        docs = [
            self._make_doc("CheckRabi", "0", {"freq": {"value": 5.0}}, {"shots": {"value": 1024}}),
            self._make_doc("CheckT1", "1", {"amp": {"value": 0.5}}, {}),
        ]
        repo = MagicMock()
        repo.list_by_execution.return_value = docs

        loader = SnapshotParameterLoader("exec-001", "proj-1", repository=repo)
        loader._load()

        assert loader._cache is not None
        assert len(loader._cache) == 2
        assert ("CheckRabi", "0") in loader._cache
        assert ("CheckT1", "1") in loader._cache

        repo.list_by_execution.assert_called_once_with(
            project_id="proj-1",
            execution_id="exec-001",
            order_by="start_at",
            limit=DEFAULT_SNAPSHOT_LIMIT,
        )

    def test_load_uses_custom_limit(self) -> None:
        """Test that _load uses the configured limit."""
        repo = MagicMock()
        repo.list_by_execution.return_value = []

        loader = SnapshotParameterLoader("exec-001", "proj-1", limit=42, repository=repo)
        loader._load()

        assert repo.list_by_execution.call_args.kwargs["limit"] == 42

    def test_load_is_lazy_and_cached(self) -> None:
        """Test that _load only queries the database once."""
        repo = MagicMock()
        repo.list_by_execution.return_value = []

        loader = SnapshotParameterLoader("exec-001", "proj-1", repository=repo)
        loader._load()
        loader._load()  # second call should be a no-op

        repo.list_by_execution.assert_called_once()

    def test_load_handles_db_exception(self) -> None:
        """Test that _load sets empty cache on database failure."""
        repo = MagicMock()
        repo.list_by_execution.side_effect = RuntimeError("DB connection failed")

        loader = SnapshotParameterLoader("exec-001", "proj-1", repository=repo)
        loader._load()

        assert loader._cache == {}

    def test_load_handles_none_parameters(self) -> None:
        """Test that _load defaults None parameters to empty dict."""
        doc = MagicMock()
        doc.name = "TaskA"
        doc.qid = "0"
        doc.input_parameters = None
        doc.run_parameters = None
        doc.invocation = None

        repo = MagicMock()
        repo.list_by_execution.return_value = [doc]

        loader = SnapshotParameterLoader("exec-001", "proj-1", repository=repo)
        loader._load()

        assert loader._cache is not None
        assert loader._cache[("TaskA", "0")] == [(None, {}, {})]


class TestSnapshotParameterLoaderGetSnapshot:
    """Test SnapshotParameterLoader.get_snapshot method."""

    def _make_loader_with_cache(self, cache: _CacheType) -> SnapshotParameterLoader:
        loader = SnapshotParameterLoader("exec-001", "proj-1")
        loader._cache = cache
        return loader

    def test_get_snapshot_returns_cached_data(self) -> None:
        cache: _CacheType = {
            ("CheckRabi", "0"): [
                (
                    None,
                    {"freq": {"value": 5.0, "unit": "GHz"}},
                    {"shots": {"value": 1024}},
                )
            ]
        }
        loader = self._make_loader_with_cache(cache)

        result = loader.get_snapshot("CheckRabi", "0")

        assert result is not None
        input_params, run_params = result
        assert input_params == {"freq": {"value": 5.0, "unit": "GHz"}}
        assert run_params == {"shots": {"value": 1024}}

    def test_get_snapshot_returns_none_for_missing_key(self) -> None:
        loader = self._make_loader_with_cache({})
        assert loader.get_snapshot("NonExistent", "0") is None

    def test_get_snapshot_triggers_lazy_load(self) -> None:
        """Test that get_snapshot calls _load when cache is None."""
        loader = SnapshotParameterLoader("exec-001", "proj-1")
        assert loader._cache is None

        with patch.object(loader, "_load") as mock_load:

            def set_cache() -> None:
                loader._cache = {}

            mock_load.side_effect = set_cache
            result = loader.get_snapshot("TaskA", "0")

        mock_load.assert_called_once()
        assert result is None


class TestSnapshotCallIdentity:
    """Execution replay restores each repeated call's own record."""

    def _loader(self, cache: _CacheType) -> SnapshotParameterLoader:
        loader = SnapshotParameterLoader("exec-001", "proj-1")
        loader._cache = cache
        return loader

    def test_repeated_calls_restore_their_own_records(self) -> None:
        loader = self._loader(
            {
                ("CheckRamsey", "0"): [
                    (
                        _invocation("ramsey_coarse"),
                        {"f": {"value": 1}},
                        {"detuning": {"value": 1e-3}},
                    ),
                    (
                        _invocation("ramsey_fine"),
                        {"f": {"value": 2}},
                        {"detuning": {"value": 2e-4}},
                    ),
                ]
            }
        )

        assert loader.get_snapshot("CheckRamsey", "0", _invocation("ramsey_fine")) == (
            {"f": {"value": 2}},
            {"detuning": {"value": 2e-4}},
        )
        assert loader.get_snapshot("CheckRamsey", "0", _invocation("ramsey_coarse")) == (
            {"f": {"value": 1}},
            {"detuning": {"value": 1e-3}},
        )

    def test_call_identity_includes_the_step(self) -> None:
        loader = self._loader(
            {("CheckRamsey", "0"): [(_invocation("ramsey", step_id="first"), {}, {})]}
        )

        assert loader.get_snapshot("CheckRamsey", "0", _invocation("ramsey", "second")) is None

    def test_unknown_call_is_missing_rather_than_another_call(self) -> None:
        loader = self._loader(
            {("CheckRamsey", "0"): [(_invocation("ramsey_coarse"), {"f": {"value": 1}}, {})]}
        )

        assert loader.get_snapshot("CheckRamsey", "0", _invocation("ramsey_fine")) is None

    def test_one_legacy_record_without_identity_is_still_used(self) -> None:
        loader = self._loader({("CheckRabi", "0"): [(None, {"amp": {"value": 0.1}}, {})]})

        assert loader.get_snapshot("CheckRabi", "0", _invocation("CheckRabi")) == (
            {"amp": {"value": 0.1}},
            {},
        )
        assert loader.get_snapshot("CheckRabi", "0") == ({"amp": {"value": 0.1}}, {})

    def test_repeated_legacy_records_are_ambiguous(self) -> None:
        loader = self._loader(
            {
                ("CheckRabi", "0"): [
                    (None, {"amp": {"value": 0.1}}, {}),
                    (None, {"amp": {"value": 0.2}}, {}),
                ]
            }
        )

        with pytest.raises(SnapshotAmbiguityError, match="2 times without call identities"):
            loader.get_snapshot("CheckRabi", "0", _invocation("rabi_second"))

    def test_identified_records_need_an_identified_request(self) -> None:
        loader = self._loader(
            {
                ("CheckRamsey", "0"): [
                    (_invocation("ramsey_coarse"), {}, {}),
                    (_invocation("ramsey_fine"), {}, {}),
                ]
            }
        )

        with pytest.raises(SnapshotAmbiguityError, match="no call identity"):
            loader.get_snapshot("CheckRamsey", "0")

    def test_load_keeps_every_record_in_order(self) -> None:
        docs = []
        for call_id in ("ramsey_coarse", "ramsey_fine"):
            doc = MagicMock()
            doc.name = "CheckRamsey"
            doc.qid = "0"
            doc.input_parameters = {"call": {"value": call_id}}
            doc.run_parameters = {}
            doc.invocation = _invocation(call_id)
            docs.append(doc)
        repo = MagicMock()
        repo.list_by_execution.return_value = docs

        loader = SnapshotParameterLoader("exec-001", "proj-1", repository=repo)

        assert loader.get_snapshot("CheckRamsey", "0", _invocation("ramsey_coarse")) == (
            {"call": {"value": "ramsey_coarse"}},
            {},
        )
