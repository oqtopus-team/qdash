#!/usr/bin/env python3
"""Measure the NetCDF artifact preview on generated files.

Each file and limit runs in its own process, so the peak memory is its own and a crash in the
NetCDF library is reported instead of ending the benchmark. The files are deleted at the end.

Usage:
    uv run python scripts/benchmark_netcdf_preview.py
    uv run python scripts/benchmark_netcdf_preview.py --limits 50 --repeat 100 --cold
    uv run python scripts/benchmark_netcdf_preview.py --threads 4
"""

from __future__ import annotations

import argparse
import multiprocessing
import os
import resource
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
from netCDF4 import Dataset

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if TYPE_CHECKING:
    from collections.abc import Generator


@dataclass(frozen=True)
class Case:
    """A generated file: its variable's shape and how it is stored."""

    name: str
    shape: tuple[int, ...]
    complex_values: bool = False
    storage: dict[str, Any] = field(default_factory=dict)
    # Leave everything after the first index unwritten, so the file stays small on disk.
    sparse: bool = False


CASES = (
    Case("1 MB contiguous complex", (256, 256), complex_values=True),
    Case("1 MB compressed", (50, 50, 50), storage={"zlib": True}),
    Case("100 MB contiguous complex", (2500, 2500), complex_values=True),
    Case("100 MB compressed", (250, 250, 200), storage={"zlib": True}),
    Case("2 GB sparse chunked", (16384, 16384), storage={"chunksizes": (128, 128)}, sparse=True),
)


@dataclass(frozen=True)
class Measurement:
    """The latency, reads, and memory of repeated previews of one file."""

    p50_ms: float
    p95_ms: float
    read_calls: int
    values_read: int
    peak_memory_growth_mb: float


def write_case(case: Case, path: Path) -> None:
    """Write ``case`` with random values, which compress badly, as measured signals do."""
    rng = np.random.default_rng(0)
    with Dataset(path, mode="w") as dataset:
        dimensions = tuple(f"d{axis}" for axis in range(len(case.shape)))
        for dimension, size in zip(dimensions, case.shape, strict=True):
            dataset.createDimension(dimension, size)
            dataset.createVariable(f"axes_{dimension}", "f8", (dimension,))[:] = np.arange(size)
        datatype: Any = "f8"
        if case.complex_values:
            datatype = dataset.createCompoundType(np.dtype([("r", "f8"), ("i", "f8")]), "c16")
        variable = dataset.createVariable("data", datatype, dimensions, **case.storage)
        for index in range(1 if case.sparse else case.shape[0]):
            block = rng.normal(size=case.shape[1:])
            if case.complex_values:
                pairs = np.empty(block.shape, dtype=datatype.dtype)
                pairs["r"], pairs["i"] = block, -block
                block = pairs
            variable[index] = block


def drop_from_page_cache(path: Path) -> None:
    """Ask the kernel to forget the file, so the next read comes from storage."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
        os.posix_fadvise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(descriptor)


def count_reads(path: Path, limit: int) -> tuple[int, int]:
    """Count the read calls of one preview and the values they return."""
    from qdash.api.services import artifact_preview_service as service

    reads: list[int] = []

    class CountingVariable:
        def __init__(self, variable: Any) -> None:
            self._variable = variable

        def __getattr__(self, name: str) -> Any:
            return getattr(self._variable, name)

        def __getitem__(self, key: Any) -> Any:
            values = self._variable[key]
            reads.append(int(np.size(values)))
            return values

    @contextmanager
    def open_counting(file: Path, mode: Literal["r"]) -> Generator[SimpleNamespace]:
        with Dataset(file, mode=mode) as dataset:
            yield SimpleNamespace(
                ncattrs=dataset.ncattrs,
                getncattr=dataset.getncattr,
                variables={name: CountingVariable(v) for name, v in dataset.variables.items()},
            )

    service.Dataset = open_counting
    try:
        service.preview_netcdf(path, limit)
    finally:
        service.Dataset = Dataset
    return len(reads), sum(reads)


def peak_memory_mb() -> float:
    """The largest resident size this process has had."""
    status = Path("/proc/self/status")
    if status.exists():
        # Linux starts ru_maxrss at the peak of the parent, which wrote the files.
        fields = dict(line.split(":", 1) for line in status.read_text().splitlines())
        return int(fields["VmHWM"].split()[0]) / 1024
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024 if sys.platform == "darwin" else 1024)


def measure(path: Path, limit: int, repeat: int, threads: int, *, cold: bool) -> Measurement:
    """Preview ``path`` ``repeat`` times from ``threads`` threads."""
    from qdash.api.services.artifact_preview_service import preview_netcdf

    def preview_once(_: int) -> float:
        if cold:
            drop_from_page_cache(path)
        started = time.perf_counter()
        preview_netcdf(path, limit)
        return (time.perf_counter() - started) * 1000

    before = peak_memory_mb()
    with ThreadPoolExecutor(threads) as executor:
        durations = list(executor.map(preview_once, range(repeat)))
    growth = peak_memory_mb() - before
    read_calls, values_read = count_reads(path, limit)
    return Measurement(
        p50_ms=float(np.percentile(durations, 50)),
        p95_ms=float(np.percentile(durations, 95)),
        read_calls=read_calls,
        values_read=values_read,
        peak_memory_growth_mb=growth,
    )


def main() -> None:
    """Write the files, measure each, and print a Markdown table."""
    parser = argparse.ArgumentParser(description="Measure the NetCDF artifact preview")
    parser.add_argument("--limits", type=int, nargs="+", default=[50, 100, 1000])
    parser.add_argument("--repeat", type=int, default=20, help="Previews per file and limit")
    parser.add_argument("--threads", type=int, default=1, help="Previews running at once")
    parser.add_argument("--cold", action="store_true", help="Drop the page cache before each read")
    args = parser.parse_args()
    if args.cold and not hasattr(os, "posix_fadvise"):
        parser.error("--cold needs posix_fadvise, which this platform does not have")
    if args.cold and args.threads > 1:
        parser.error(
            "--cold needs one thread: previews wait in turn, and the first fills the cache"
        )

    print("| File | Limit | p50 ms | p95 ms | Read calls | Values read | Peak memory growth MB |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    with tempfile.TemporaryDirectory() as directory:
        for case in CASES:
            path = Path(directory) / f"{case.name.replace(' ', '_')}.nc"
            write_case(case, path)
            for limit in args.limits:
                context = multiprocessing.get_context("spawn")
                with ProcessPoolExecutor(1, mp_context=context) as executor:
                    try:
                        result = executor.submit(
                            measure, path, limit, args.repeat, args.threads, cold=args.cold
                        ).result()
                    except BrokenProcessPool:
                        print(f"| {case.name} | {limit} | crashed | | | | |")
                        continue
                print(
                    f"| {case.name} | {limit} | {result.p50_ms:.1f} | {result.p95_ms:.1f} | "
                    f"{result.read_calls} | {result.values_read} | "
                    f"{result.peak_memory_growth_mb:.1f} |"
                )
            path.unlink()


if __name__ == "__main__":
    main()
