"""The filter benchmark's arrangements agree on what passes and what is measured."""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from . import _filter_bench
from ._filter_bench import ARRANGEMENTS, WORKLOADS, Workload, check_parity, compare, main

_SMALL = {w.name: replace(w, qubits=min(w.qubits, 32)) for w in WORKLOADS}


@pytest.mark.parametrize("workload", _SMALL.values(), ids=_SMALL)
def test_every_arrangement_passes_the_same_qubits_and_measures_the_same_values(
    workload: Workload,
) -> None:
    results = compare(workload, repeats=1)

    assert tuple(results) == ARRANGEMENTS
    kept = round(workload.qubits * (1 - workload.excluded))
    filtered = [results[a] for a in ARRANGEMENTS if a != "no-filter"]
    assert {len(r.passed) for r in filtered} == {kept}
    planned = results["no-filter"].dispatched_ops
    assert {r.dispatched_ops + r.excluded_ops for r in filtered} == {planned}


def test_a_run_repeats_exactly_on_the_virtual_clock() -> None:
    first, second = (compare(_SMALL["heterogeneous"], repeats=1) for _ in range(2))
    for arrangement in ARRANGEMENTS:
        assert first[arrangement].makespan_s == second[arrangement].makespan_s
        assert first[arrangement].batches == second[arrangement].batches


def test_a_slow_qubit_holds_the_others_up_only_at_a_barrier() -> None:
    (workload,) = (w for w in WORKLOADS if w.name == "long-tail")
    results = compare(workload, repeats=1)
    assert results["incremental"].makespan_s < results["barrier-before"].makespan_s


def test_a_lost_value_is_refused() -> None:
    workload = _SMALL["uniform"]
    results = compare(workload, repeats=1)
    results["planning"].values.popitem()
    with pytest.raises(RuntimeError, match="planning measured other values"):
        check_parity(workload, results)


@pytest.mark.parametrize("name", ["uniform", "1q-to-2q"])
def test_a_filter_that_leaves_every_qubit_out_is_measured_too(
    name: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workload = replace(_SMALL[name], excluded=1.0)
    monkeypatch.setattr(_filter_bench, "WORKLOADS", (workload,))

    assert main(["--workloads", name, "--repeats", "1"]) == 0

    _header, _rule, *rows = capsys.readouterr().out.splitlines()
    assert len(rows) == len(ARRANGEMENTS)
    results = compare(workload, repeats=1)
    for arrangement in ARRANGEMENTS[1:]:
        result = results[arrangement]
        assert result.passed == frozenset() and result.dispatched_ops == workload.qubits
        assert math.isnan(result.mean_end_s)


@pytest.mark.parametrize(("count", "kinds_without_any"), [(0, 2), (1, 1)])
def test_a_sweep_too_short_for_every_kind_says_so(
    count: int, kinds_without_any: int, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--sweep", str(count)]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert sum(line.endswith(": 0 workloads") for line in lines) == kinds_without_any
