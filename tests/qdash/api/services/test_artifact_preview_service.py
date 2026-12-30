"""``preview_netcdf`` reads one NetCDF file at a time."""

from __future__ import annotations

import threading
from contextlib import suppress
from typing import TYPE_CHECKING, Self

from qdash.api.services import artifact_preview_service
from qdash.api.services.artifact_preview_service import preview_netcdf

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest


def _run_in_two_threads(function: Callable[[], object]) -> None:
    threads = [threading.Thread(target=function) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)


def test_two_previews_never_have_a_file_open_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    both_open = threading.Barrier(2)
    overlaps: list[bool] = []

    class ProbeDataset:
        """Waits for a second open file instead of reading, which would crash the process."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> Self:
            try:
                both_open.wait(0.2)
            except threading.BrokenBarrierError:
                overlaps.append(False)
            else:
                overlaps.append(True)
            raise ValueError("probe")

        def __exit__(self, *_args: object) -> None:
            pass

    def preview() -> None:
        with suppress(ValueError):
            preview_netcdf(tmp_path / "raw.nc")

    monkeypatch.setattr(artifact_preview_service, "Dataset", ProbeDataset)

    _run_in_two_threads(preview)

    assert overlaps == [False, False]
