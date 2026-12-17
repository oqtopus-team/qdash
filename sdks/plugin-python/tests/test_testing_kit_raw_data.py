"""The conformance kit's checks of the raw data a task hands QDash to save as NetCDF files."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RawDataPolicy,
    RunResult,
)
from qdash.plugin_sdk.testing import assert_task_conforms, isolated_task_registry

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


class RawBackend(BaseBackend):
    name = "raw_lab"

    def __init__(self) -> None:
        self.instance: object | None = None

    @override
    def connect(self) -> None:
        self.instance = object()

    @override
    def get_instance(self) -> object:
        return self.instance


class SavesItself:
    """A NetCDFArtifact without NumPy: it writes a placeholder file."""

    def save_netcdf(self, path: Path) -> Path:
        path.write_bytes(b"CDF")
        return path


class FailsToSave:
    def save_netcdf(self, path: Path) -> Path:
        raise OSError("disk full")


class MissingModule:
    """An artifact whose serializer needs a module that is not installed."""

    def __init__(self, module: str) -> None:
        self.module = module

    def save_netcdf(self, path: Path) -> Path:
        raise ModuleNotFoundError(f"No module named {self.module!r}", name=self.module)


def raw_task(
    raw_data: object,
    *,
    policy: RawDataPolicy | str | None = None,
    post_raw_data: list[Any] | None = None,
    batch_raw_data: object = None,
) -> type[BaseTask]:
    """Return a registered task whose run yields ``raw_data`` (and the other given values)."""

    class RawTask(BaseTask):
        name = "RawTask"
        backend = "raw_lab"
        task_type = "qubit"
        output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = dict[str, OutputParameterSpec]()

        @override
        def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
            return PreProcessResult()

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            return RunResult(raw_result=None)

        @override
        def extract_raw_data(self, run_result: RunResult) -> list[Any]:
            return raw_data  # ty: ignore[invalid-explicit-return]

        @override
        def postprocess(
            self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
        ) -> PostProcessResult:
            return PostProcessResult(output_parameters={}, raw_data=post_raw_data or [])

    if policy is not None:
        # A test may declare a value outside RawDataPolicy, as a misconfigured plugin would.
        RawTask.raw_data_policy = policy  # ty: ignore[invalid-assignment]
    if batch_raw_data is not None:

        class BatchRawTask(RawTask):
            name = "BatchRawTask"

            @override
            def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
                return RunResult(raw_result=None)

            @override
            def extract_batch_raw_data(
                self, backend: BaseBackend, run_result: RunResult, qids: list[str]
            ) -> dict[str, list[Any]]:
                return batch_raw_data  # ty: ignore[invalid-explicit-return]

        return BatchRawTask
    return RawTask


def check(task_cls: type[BaseTask], **kwargs: Any) -> PostProcessResult | None:
    backend = RawBackend()
    backend.connect()
    return assert_task_conforms(task_cls, backend=backend, **kwargs)


def test_the_default_policy_is_optional_so_existing_tasks_keep_working() -> None:
    assert BaseTask.raw_data_policy == "optional"
    with isolated_task_registry():
        assert check(raw_task([])) is not None


@pytest.mark.parametrize("policy", ["optional", "required"])
def test_a_netcdf_artifact_passes_under_optional_and_required(policy: RawDataPolicy) -> None:
    with isolated_task_registry():
        assert check(raw_task([SavesItself()], policy=policy)) is not None


def test_required_raw_data_must_not_be_empty() -> None:
    with (
        isolated_task_registry(),
        pytest.raises(AssertionError, match=r"'required' but extract_raw_data\(\) returned no"),
    ):
        check(raw_task([], policy="required"))


def test_a_task_without_raw_data_returns_none() -> None:
    with isolated_task_registry():
        assert check(raw_task([], policy="none")) is not None
        with pytest.raises(AssertionError, match=r"'none' but extract_raw_data\(\) returned 1"):
            check(raw_task([SavesItself()], policy="none"))


def test_an_unknown_policy_is_rejected_before_the_task_runs() -> None:
    with (
        isolated_task_registry(),
        pytest.raises(AssertionError, match="raw_data_policy 'always' is not one of"),
    ):
        assert_task_conforms(raw_task([], policy="always"))


def test_extract_raw_data_must_return_a_list() -> None:
    with (
        isolated_task_registry(),
        pytest.raises(AssertionError, match=r"extract_raw_data\(\) returned tuple, not a list"),
    ):
        check(raw_task((SavesItself(),)))


def test_an_artifact_that_fails_to_save_is_reported() -> None:
    with (
        isolated_task_registry(),
        pytest.raises(AssertionError, match="item 0 failed to save as NetCDF: OSError: disk full"),
    ):
        check(raw_task([FailsToSave()]))


@pytest.mark.parametrize(
    "item",
    [
        pytest.param("not data", id="string"),
        pytest.param({"signal": [1.0]}, id="mapping"),
        pytest.param(object(), id="object"),
        pytest.param(None, id="none"),
    ],
)
def test_an_item_that_is_neither_an_artifact_nor_a_numeric_array_is_rejected(
    item: object,
) -> None:
    pytest.importorskip("numpy")
    with (
        isolated_task_registry(),
        pytest.raises(AssertionError, match="neither a NetCDFArtifact nor a numeric array"),
    ):
        check(raw_task([item]))


def test_numeric_arrays_and_raw_data_models_are_written_to_netcdf() -> None:
    np = pytest.importorskip("numpy")
    pytest.importorskip("netCDF4")
    from qdash.plugin_sdk import PreFitRawData

    pre_fit = PreFitRawData(
        target="Q00",
        data=np.array([1 + 1j, 2 - 1j]),
        axes={"frequency_ghz": np.array([5.0, 5.1])},
        source_type="lab.sweep",
    )
    with isolated_task_registry():
        assert check(raw_task([pre_fit, [1.0, 2.0], np.arange(3)], policy="required"))


def test_a_module_missing_from_the_artifact_serializer_is_reported() -> None:
    with (
        isolated_task_registry(),
        pytest.raises(AssertionError, match="item 0 failed to save as NetCDF: ModuleNotFoundError"),
    ):
        check(raw_task([MissingModule("plugin_serializer")]))


def test_missing_netcdf4_skips_the_write_only_when_netcdf4_is_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import qdash.plugin_sdk._testing_raw_data as raw_data_checks

    with isolated_task_registry():
        monkeypatch.setattr(raw_data_checks, "_netcdf4_installed", lambda: True)
        with pytest.raises(AssertionError, match="ModuleNotFoundError: No module named 'netCDF4'"):
            check(raw_task([MissingModule("netCDF4")]))

        monkeypatch.setattr(raw_data_checks, "_netcdf4_installed", lambda: False)
        assert check(raw_task([MissingModule("netCDF4")])) is not None
        with pytest.raises(AssertionError, match="ModuleNotFoundError"):
            check(raw_task([MissingModule("plugin_serializer")]))


def test_a_task_without_raw_data_returns_none_from_postprocess_too() -> None:
    with (
        isolated_task_registry(),
        pytest.raises(
            AssertionError,
            match=r"'none' but PostProcessResult\.raw_data returned 1 raw data item",
        ),
    ):
        check(raw_task([], policy="none", post_raw_data=[SavesItself()]))


def test_postprocess_raw_data_is_checked_too() -> None:
    with isolated_task_registry():
        assert check(raw_task([], post_raw_data=[SavesItself()])) is not None
        with pytest.raises(
            AssertionError, match=r"PostProcessResult\.raw_data item 0 failed to save"
        ):
            check(raw_task([], post_raw_data=[FailsToSave()]))


def test_batch_raw_data_maps_each_qid_to_savable_items() -> None:
    with isolated_task_registry():
        assert check(raw_task([], batch_raw_data={"0": [SavesItself()]}), qid="0")


@pytest.mark.parametrize(
    ("batch_raw_data", "policy", "message"),
    [
        pytest.param([[]], None, "returned list, not a mapping", id="not-a-mapping"),
        pytest.param({"0": [], "9": []}, None, r"qids \['9'\] outside the batch", id="stray-qid"),
        pytest.param({"0": ()}, None, r"\['0'\] returned tuple, not a list", id="tuple"),
        pytest.param(
            {"0": [FailsToSave()]}, None, r"\['0'\] item 0 failed to save", id="unsavable"
        ),
        pytest.param({}, "required", r"\['0'\] returned no raw data", id="required-missing"),
    ],
)
def test_batch_raw_data_violations_name_the_qid(
    batch_raw_data: object, policy: RawDataPolicy | None, message: str
) -> None:
    # The single-qid run satisfies the policy, so only the batch check can fail.
    single = [SavesItself()] if policy == "required" else []
    with isolated_task_registry(), pytest.raises(AssertionError, match=message):
        check(raw_task(single, policy=policy, batch_raw_data=batch_raw_data), qid="0")


def test_run_batch_false_skips_the_batch_check() -> None:
    with isolated_task_registry():
        assert check(raw_task([], batch_raw_data=[[]]), run_batch=False) is not None
