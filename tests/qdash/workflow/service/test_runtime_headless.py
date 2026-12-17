"""Workflow execution keeps Plotly from opening a browser renderer."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

import plotly.io as pio
import pytest

from qdash.workflow.service._internal.runtime.headless import (
    PLOTLY_RENDERER_ENV,
    disable_interactive_plotly,
)

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def browser_renderer() -> Iterator[None]:
    """Start each test from the renderer Plotly picks on a host with a browser."""
    previous = pio.renderers.default
    pio.renderers.default = "browser"
    yield
    pio.renderers.default = previous


@pytest.mark.parametrize("value", [None, "", "   "])
def test_renderer_is_disabled_when_none_is_requested(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(PLOTLY_RENDERER_ENV, raising=False)
    else:
        monkeypatch.setenv(PLOTLY_RENDERER_ENV, value)

    disable_interactive_plotly()

    assert pio.renderers.default == ""
    # A blank value would make Plotly raise ValueError when it is first imported.
    assert PLOTLY_RENDERER_ENV not in os.environ


def test_an_explicitly_requested_renderer_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PLOTLY_RENDERER_ENV, "json")
    pio.renderers.default = "json"

    disable_interactive_plotly()

    assert pio.renderers.default == "json"


def test_a_missing_plotly_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PLOTLY_RENDERER_ENV, raising=False)
    # A None entry makes ``import plotly.io`` raise ImportError, as on a host without Plotly.
    monkeypatch.setitem(sys.modules, "plotly.io", None)

    disable_interactive_plotly()

    # The import failed before any renderer was touched.
    assert pio.renderers.default == "browser"
