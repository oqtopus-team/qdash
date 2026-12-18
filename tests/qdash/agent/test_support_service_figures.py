"""Which result figures the agent loads as vision inputs."""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from qdash.agent.services import support_service
from qdash.agent.services.support_service import AgentSupportService

_PNG = b"\x89PNG\r\n\x1a\nPNG"
_JPEG = b"\xff\xd8\xffJPEG"
_WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "
_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"/>'


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> AgentSupportService:
    monkeypatch.setattr(support_service, "resolve_calib_data_path", Path)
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
