"""Figure contract: FigureArtifact validation and role metadata on every figure type."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.plugin_sdk import PNG_SIGNATURE, FigureArtifact, PostProcessResult, set_figure_role
from qdash.plugin_sdk.figures import FIGURE_ROLE_META_KEY, figure_role_suffix, normalize_figure_role

PNG = PNG_SIGNATURE + b"payload"


class _Layout:
    def __init__(self) -> None:
        self.meta: Any = None


class _PlotlyLikeFigure:
    """Minimal stand-in for a Plotly figure: ``layout.meta`` and ``update_layout``."""

    def __init__(self) -> None:
        self.layout = _Layout()

    def update_layout(self, meta: dict[str, Any]) -> None:
        self.layout.meta = meta


@pytest.mark.parametrize(
    ("role", "expected"),
    [("raw", "raw"), (" Marked ", "marked"), ("fit", ""), (None, ""), (3, "")],
)
def test_normalize_figure_role(role: object, expected: str) -> None:
    assert normalize_figure_role(role) == expected


def test_figure_artifact_requires_a_payload() -> None:
    with pytest.raises(ValueError, match="png_bytes or plotly_json"):
        FigureArtifact()


def test_figure_artifact_rejects_non_png_bytes() -> None:
    with pytest.raises(ValueError, match="not PNG"):
        FigureArtifact(png_bytes=b"GIF89a")


def test_figure_artifact_rejects_non_mapping_json() -> None:
    with pytest.raises(TypeError, match="mapping"):
        FigureArtifact(plotly_json="{}")  # ty: ignore[invalid-argument-type]


def test_figure_artifact_normalizes_and_validates_role() -> None:
    assert FigureArtifact(png_bytes=PNG, role=" RAW ").role == "raw"
    with pytest.raises(ValueError, match="Unsupported figure role"):
        FigureArtifact(png_bytes=PNG, role="fit")


def test_figure_artifact_is_hashable_and_immutable() -> None:
    artifact = FigureArtifact(png_bytes=PNG, plotly_json={"data": []})
    hash(artifact)
    with pytest.raises(AttributeError):
        artifact.role = "raw"  # ty: ignore[invalid-assignment]


def test_figure_artifact_keeps_a_copy_of_plotly_json() -> None:
    meta = {FIGURE_ROLE_META_KEY: "raw"}
    data = [{"y": [1, 2]}]
    source = {"data": data, "layout": {"meta": meta}}
    artifact = FigureArtifact(plotly_json=source)

    data[0]["y"].append(3)
    data.append({"y": [9]})
    meta[FIGURE_ROLE_META_KEY] = "marked"
    source["layout"] = {}

    assert artifact.plotly_json is not None
    assert artifact.plotly_json["data"] == ({"y": (1, 2)},)
    assert figure_role_suffix(artifact) == "raw"


def test_figure_artifact_plotly_json_is_read_only() -> None:
    artifact = FigureArtifact(
        plotly_json={"data": [{"y": [1]}], "layout": {"meta": {FIGURE_ROLE_META_KEY: "raw"}}}
    )
    plotly_json: Any = artifact.plotly_json

    with pytest.raises(TypeError):
        plotly_json["data"] = []
    with pytest.raises(TypeError):
        plotly_json["layout"]["meta"][FIGURE_ROLE_META_KEY] = "marked"
    with pytest.raises(AttributeError):
        plotly_json["data"].append({})
    assert figure_role_suffix(artifact) == "raw"


class _FakeArray:
    """NumPy-free array-like: a mutable buffer exposed through ``tolist``."""

    def __init__(self, values: list[Any]) -> None:
        self.values = values

    def __setitem__(self, index: int, value: Any) -> None:
        self.values[index] = value

    def tolist(self) -> list[Any]:
        return [_FakeArray(v) if isinstance(v, list) else v for v in self.values]


class _FakeScalar:
    def tolist(self) -> float:
        return 1.5


class _SelfListing:
    def tolist(self) -> _SelfListing:
        return self


def test_figure_artifact_copies_array_likes() -> None:
    values = _FakeArray([1, [2, 3]])
    artifact = FigureArtifact(plotly_json={"data": [{"y": values, "x0": _FakeScalar()}]})

    values[0] = 99
    values.values[1][0] = 99

    assert artifact.plotly_json is not None
    trace: Any = artifact.plotly_json["data"][0]
    assert trace["y"] == (1, (2, 3))
    assert trace["x0"] == 1.5
    with pytest.raises(TypeError):
        trace["y"][0] = 99


def test_freeze_keeps_bytes_and_stops_on_self_listing_objects() -> None:
    marker = _SelfListing()
    artifact = FigureArtifact(plotly_json={"b": bytearray(b"ab"), "s": "text", "o": marker})

    assert artifact.plotly_json is not None
    assert artifact.plotly_json["b"] == b"ab"
    assert type(artifact.plotly_json["b"]) is bytes
    assert artifact.plotly_json["s"] == "text"
    assert artifact.plotly_json["o"] is marker


def test_tagging_a_frozen_artifact_copies_its_json() -> None:
    artifact = FigureArtifact(
        plotly_json={"data": [], "layout": {"meta": {FIGURE_ROLE_META_KEY: "raw"}}}
    )
    marked = set_figure_role(artifact, "marked")
    retagged = set_figure_role(artifact.plotly_json, "marked")

    assert figure_role_suffix(artifact) == "raw"
    assert figure_role_suffix(marked) == "marked"
    assert retagged["layout"]["meta"] == {FIGURE_ROLE_META_KEY: "marked"}
    assert figure_role_suffix(FigureArtifact(plotly_json=retagged)) == "marked"


def test_role_on_plotly_like_figure_is_set_in_place() -> None:
    fig = _PlotlyLikeFigure()
    assert set_figure_role(fig, "marked") is fig
    assert fig.layout.meta == {FIGURE_ROLE_META_KEY: "marked"}
    assert figure_role_suffix(fig) == "marked"


def test_role_on_figure_artifact_returns_a_copy() -> None:
    artifact = FigureArtifact(png_bytes=PNG)
    marked = set_figure_role(artifact, "marked")
    assert artifact.role is None
    assert marked.role == "marked"
    assert figure_role_suffix(artifact) == ""
    assert figure_role_suffix(marked) == "marked"


def test_figure_artifact_role_falls_back_to_plotly_json_meta() -> None:
    artifact = FigureArtifact(
        plotly_json={"data": [], "layout": {"meta": {FIGURE_ROLE_META_KEY: "raw"}}}
    )
    assert figure_role_suffix(artifact) == "raw"
    assert figure_role_suffix(set_figure_role(artifact, "marked")) == "marked"


def test_role_on_plotly_json_mapping_keeps_the_original() -> None:
    fig = {"data": [{"y": [1]}], "layout": {"title": "t", "meta": {"other": 1}}}
    marked = set_figure_role(fig, "marked")
    assert fig["layout"]["meta"] == {"other": 1}
    assert marked["layout"] == {"title": "t", "meta": {"other": 1, FIGURE_ROLE_META_KEY: "marked"}}
    assert marked["data"] == fig["data"]
    assert figure_role_suffix(fig) == ""
    assert figure_role_suffix(marked) == "marked"


@pytest.mark.parametrize(
    "fig",
    [
        {},
        {"layout": None},
        {"layout": {"meta": "x"}},
        {"layout": {"meta": {FIGURE_ROLE_META_KEY: "fit"}}},
        PNG,
        object(),
    ],
)
def test_role_suffix_is_empty_without_an_allowed_role(fig: object) -> None:
    assert figure_role_suffix(fig) == ""


def test_post_process_result_accepts_every_figure_type() -> None:
    figures = [_PlotlyLikeFigure(), FigureArtifact(png_bytes=PNG), {"data": []}, PNG]
    result = PostProcessResult(output_parameters={}, figures=figures)
    assert result.figures == figures
