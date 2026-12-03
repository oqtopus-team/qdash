"""Equality of the fake Qubex fallback result."""

from __future__ import annotations

from qdash.workflow.engine.backend.fake.fake_qubex.results import _FallbackResult


def _identical_pair() -> tuple[_FallbackResult, _FallbackResult]:
    figure = object()
    return (
        _FallbackResult(data={"x": 1}, figure=figure, figures={"f": figure}),
        _FallbackResult(data={"x": 1}, figure=figure, figures={"f": figure}),
    )


# __eq__ and __ne__ are checked in separate tests: asserting one result and then its
# negation in the same test is reported by CodeQL as a redundant comparison.
def test_identical_results_are_equal() -> None:
    a, b = _identical_pair()
    assert a == b


def test_identical_results_are_not_unequal() -> None:
    a, b = _identical_pair()
    assert (a != b) is False


def test_different_figure_breaks_equality() -> None:
    a = _FallbackResult(data={"x": 1}, figure=object())
    b = _FallbackResult(data={"x": 1}, figure=object())
    assert (a == b) is False


def test_different_figure_is_unequal() -> None:
    a = _FallbackResult(data={"x": 1}, figure=object())
    b = _FallbackResult(data={"x": 1}, figure=object())
    assert a != b


def test_different_figures_mapping_is_unequal() -> None:
    c = _FallbackResult(data={"x": 1}, figures={"f": 1})
    d = _FallbackResult(data={"x": 1}, figures={"f": 2})
    assert c != d


def test_different_entries_differ() -> None:
    assert _FallbackResult(data={"x": 1}) != _FallbackResult(data={"x": 2})


def test_a_plain_dict_compares_by_entries() -> None:
    result = _FallbackResult(data={"x": 1}, figure=object())
    assert result == {"x": 1}
    plain: dict[str, int] = {"x": 1}
    assert plain == result  # the reflected comparison from a plain dict
    assert not result != {"x": 1}  # noqa: SIM202 - exercises __ne__ directly
    assert result != {"x": 2}
    assert _FallbackResult(data=3) == {"data": 3}
