"""The conformance kit's checks of the raw data a task hands QDash to save as files."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    BatchRunner,
    OutputParameterSpec,
    PostProcessResult,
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


class WritesNothing:
    """A serializer that returns without writing the file."""

    def save_netcdf(self, path: Path) -> Path:
        return path


class WritesEmptyFile:
    def save_netcdf(self, path: Path) -> Path:
        path.touch()
        return path


class WritesDirectory:
    def save_netcdf(self, path: Path) -> Path:
        path.mkdir()
        return path


class WritesSymlink:
    def save_netcdf(self, path: Path) -> Path:
        target = path.with_name(f"{path.name}.target")
        target.write_bytes(b"CDF")
        path.symlink_to(target)
        return path


class MissingModule:
    """An artifact whose serializer needs a module that is not installed."""

    def __init__(self, module: str) -> None:
        self.module = module

    def save_netcdf(self, path: Path) -> Path:
        raise ModuleNotFoundError(f"No module named {self.module!r}", name=self.module)


def raw_task(
    raw_data: object,
    *,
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
        def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
            pass

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            return RunResult(raw_result=None)

        @override
        def extract_raw_data(
            self, backend: BaseBackend, qid: str, run_result: RunResult
        ) -> list[Any]:
            return raw_data  # ty: ignore[invalid-explicit-return]

        @override
        def postprocess(
            self, backend: BaseBackend, qid: str, run_result: RunResult
        ) -> PostProcessResult:
            return PostProcessResult(output_parameters={}, raw_data=post_raw_data or [])

    if batch_raw_data is not None:

        class BatchRawRunner(BatchRunner):
            @override
            def run(self, backend: Any, qids: list[str]) -> RunResult:
                return RunResult(raw_result=None)

            @override
            def extract_raw_data(
                self, backend: Any, qids: list[str], run_result: RunResult
            ) -> dict[str, list[Any]]:
                return batch_raw_data  # ty: ignore[invalid-explicit-return]

        class BatchRawTask(RawTask):
            name = "BatchRawTask"
            batch_runner = BatchRawRunner()

        return BatchRawTask
    return RawTask


def check(task_cls: type[BaseTask], **kwargs: Any) -> PostProcessResult | None:
    backend = RawBackend()
    backend.connect()
    return assert_task_conforms(task_cls, backend=backend, **kwargs)


def test_raw_data_is_optional_by_default() -> None:
    with isolated_task_registry():
        assert check(raw_task([])) is not None
        assert check(raw_task([SavesItself()])) is not None


def test_require_raw_data_rejects_an_empty_extract_raw_data() -> None:
    with isolated_task_registry():
        assert check(raw_task([SavesItself()]), require_raw_data=True) is not None
        with pytest.raises(
            AssertionError,
            match=r"extract_raw_data\(\) returned no raw data, but require_raw_data is set",
        ):
            check(raw_task([]), require_raw_data=True)


def test_require_raw_data_is_not_met_by_postprocess_raw_data() -> None:
    # Only data extracted before postprocess survives a failed fit.
    with (
        isolated_task_registry(),
        pytest.raises(AssertionError, match="returned no raw data"),
    ):
        check(raw_task([], post_raw_data=[SavesItself()]), require_raw_data=True)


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
        pytest.raises(
            AssertionError, match="neither a RawDataArtifact, a NetCDFArtifact, nor a numeric array"
        ),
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
        assert check(raw_task([pre_fit, [1.0, 2.0], np.arange(3)]), require_raw_data=True)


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
    ("batch_raw_data", "require", "message"),
    [
        pytest.param([[]], False, "returned list, not a mapping", id="not-a-mapping"),
        pytest.param({"0": [], "9": []}, False, r"qids \['9'\] outside the batch", id="stray-qid"),
        pytest.param({"0": ()}, False, r"\['0'\] returned tuple, not a list", id="tuple"),
        pytest.param(
            {"0": [FailsToSave()]}, False, r"\['0'\] item 0 failed to save", id="unsavable"
        ),
        pytest.param({}, True, r"\['0'\] returned no raw data", id="required-missing"),
    ],
)
def test_batch_raw_data_violations_name_the_qid(
    batch_raw_data: object, require: bool, message: str
) -> None:
    # The single-qid run returns raw data, so only the batch check can fail.
    with isolated_task_registry():
        task = raw_task([SavesItself()], batch_raw_data=batch_raw_data)
        with pytest.raises(AssertionError, match=message):
            check(task, qid="0", require_raw_data=require)


def test_batch_raw_data_may_be_empty_unless_required() -> None:
    with isolated_task_registry():
        assert check(raw_task([SavesItself()], batch_raw_data={"0": []}), qid="0") is not None


def test_run_batch_false_skips_the_batch_check() -> None:
    with isolated_task_registry():
        assert check(raw_task([], batch_raw_data=[[]]), run_batch=False) is not None


@pytest.mark.parametrize(
    ("artifact", "message"),
    [
        pytest.param(WritesNothing(), "without writing a regular file", id="no-file"),
        pytest.param(WritesDirectory(), "without writing a regular file", id="directory"),
        pytest.param(WritesSymlink(), "without writing a regular file", id="symlink"),
        pytest.param(WritesEmptyFile(), "wrote an empty file", id="empty"),
    ],
)
@pytest.mark.parametrize(
    ("source", "kwargs", "location"),
    [
        pytest.param(
            "single", {}, r"extract_raw_data\(\) item 0 save_netcdf", id="extract_raw_data"
        ),
        pytest.param(
            "post", {}, r"PostProcessResult\.raw_data item 0 save_netcdf", id="postprocess"
        ),
        pytest.param(
            "batch",
            {"qid": "0"},
            r"batch_runner\.extract_raw_data\(\)\['0'\] item 0 save_netcdf",
            id="batch",
        ),
    ],
)
def test_a_serializer_that_writes_no_usable_file_is_reported(
    artifact: object, message: str, source: str, kwargs: dict[str, Any], location: str
) -> None:
    if source == "single":
        task = raw_task([artifact])
    elif source == "post":
        task = raw_task([], post_raw_data=[artifact])
    else:
        task = raw_task([SavesItself()], batch_raw_data={"0": [artifact]})
    with isolated_task_registry(), pytest.raises(AssertionError, match=f"{location}.*{message}"):
        check(task, **kwargs)
