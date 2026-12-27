"""Which result figures the agent loads as vision inputs."""

from __future__ import annotations

import base64
import logging
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from qdash.agent.services.support_service import AgentSupportService

if TYPE_CHECKING:
    from pathlib import Path

_PNG = b"\x89PNG\r\n\x1a\nPNG"
_JPEG = b"\xff\xd8\xffJPEG"
_WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "
_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"/>'


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AgentSupportService:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    return AgentSupportService(
        data_access=MagicMock(),
        logger=logging.getLogger(__name__),
        max_figure_size=5 * 1024 * 1024,
    )


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_loads_png_jpeg_and_webp_figures_and_skips_svg(
    service: AgentSupportService, tmp_path: Path
) -> None:
    paths = [
        _write(tmp_path, "fit.png", _PNG),
        _write(tmp_path, "fit.webp", _WEBP),
        _write(tmp_path, "fit.jpg", _JPEG),
        _write(tmp_path, "fit.JPEG", _JPEG),
        _write(tmp_path, "fit.svg", _SVG),
    ]

    images = service.load_figures_as_base64([str(path) for path in paths])

    assert [base64.b64decode(data) for data, _role in images] == [_PNG, _WEBP, _JPEG, _JPEG]


def test_first_figure_may_be_webp_when_no_png_exists(
    service: AgentSupportService, tmp_path: Path
) -> None:
    svg = _write(tmp_path, "fit.svg", _SVG)
    webp = _write(tmp_path, "fit.webp", _WEBP)

    loaded = service.load_figure_as_base64([str(svg), str(webp)])

    assert loaded is not None
    assert base64.b64decode(loaded) == _WEBP


def test_only_svg_figures_load_nothing(service: AgentSupportService, tmp_path: Path) -> None:
    svg = _write(tmp_path, "fit.svg", _SVG)

    assert service.load_figures_as_base64([str(svg)]) == []
    assert service.load_figure_as_base64([str(svg)]) is None


def test_loads_stored_figures_by_relative_and_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calib_data = tmp_path / "calib_data"
    calib_data.mkdir()
    figure = _write(calib_data, "fit.png", _PNG)
    _write(tmp_path, "secret.png", b"secret")
    monkeypatch.setenv("CALIB_DATA_PATH", str(calib_data))
    service = AgentSupportService(
        data_access=MagicMock(), logger=logging.getLogger(__name__), max_figure_size=1024
    )

    images = service.load_figures_as_base64(
        ["fit.png", str(figure), "/app/calib_data/fit.png", "../secret.png"]
    )

    assert [base64.b64decode(data) for data, _role in images] == [_PNG] * 3


def test_never_loads_a_figure_outside_calibration_data(
    service: AgentSupportService, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    secret = _write(outside, "secret.png", _PNG)
    (tmp_path / "linked").symlink_to(outside)

    assert service.load_figures_as_base64([str(secret), "linked/secret.png", "bad\x00.png"]) == []
