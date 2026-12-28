"""Manifest of build outputs that the build tasks of scripts/ci.sh compare against."""

import importlib.util
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "dist_manifest", ROOT / "scripts/dist_manifest.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dm = _load()


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    directory = tmp_path / "dist"
    (directory / "generated").mkdir(parents=True)
    (directory / "index.js").write_text("export {};\n")
    (directory / "chunk-ABC.js").write_text("chunk\n")
    (directory / "generated" / "api.d.ts").write_text("export type A = 1;\n")
    return directory


def _check(dist: Path, manifest: Path) -> int:
    return cast("int", dm.main(["check", str(dist), str(manifest)]))


def test_unchanged_output_matches_its_manifest(dist: Path, tmp_path: Path) -> None:
    manifest = tmp_path / ".task" / "dist.json"

    assert dm.main(["write", str(dist), str(manifest)]) == 0
    assert _check(dist, manifest) == 0


@pytest.mark.parametrize(
    "change",
    [
        lambda d: (d / "chunk-ABC.js").unlink(),
        lambda d: (d / "generated" / "api.d.ts").write_text("export type A = 2;\n"),
        lambda d: (d / "extra.js").write_text(""),
    ],
    ids=["deleted-chunk", "edited-declaration", "added-file"],
)
def test_any_output_change_fails_the_check(
    dist: Path, tmp_path: Path, change: Callable[[Path], object]
) -> None:
    manifest = tmp_path / "dist.json"
    dm.main(["write", str(dist), str(manifest)])

    change(dist)

    assert _check(dist, manifest) == 1


def test_missing_manifest_or_output_fails_the_check(dist: Path, tmp_path: Path) -> None:
    manifest = tmp_path / "dist.json"
    assert _check(dist, manifest) == 1

    dm.main(["write", str(dist), str(manifest)])
    assert _check(tmp_path / "gone", manifest) == 1


def test_an_empty_build_output_is_not_recorded(tmp_path: Path) -> None:
    (tmp_path / "dist").mkdir()

    assert dm.main(["write", str(tmp_path / "dist"), str(tmp_path / "dist.json")]) == 1
    assert not (tmp_path / "dist.json").exists()
