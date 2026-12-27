"""Which built web UI ``qdash server start`` serves: ``--ui-dir``, the wheel's, or ``ui/dist``.

An editable install runs from a source checkout without a bundled UI, so a built ``ui/dist``
of that checkout is served when nothing else is. The checkout is recognized only next to the
running ``src/qdash`` package; ``ui/`` must resolve inside the checkout and ``ui/dist`` inside
that ``ui/``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from qdash.runtime import server
from qdash.runtime.server import ServerOptions, ServerOptionsError

PROJECT_NAME = "qdash-app"
"""The root project's distribution name; the import package stays ``qdash``."""
PYPROJECT = f'[project]\nname = "{PROJECT_NAME}"\n'


def _checkout(root: Path, *, built: bool = True, name: str = PROJECT_NAME) -> Path:
    """A minimal source checkout: pyproject, src/qdash, ui/package.json, and maybe ui/dist."""
    (root / "src" / "qdash").mkdir(parents=True)
    (root / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n', encoding="utf-8")
    (root / "ui").mkdir()
    (root / "ui" / "package.json").write_text("{}", encoding="utf-8")
    if built:
        (root / "ui" / "dist").mkdir()
        (root / "ui" / "dist" / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return root


def _built(directory: Path) -> Path:
    directory.mkdir(parents=True)
    (directory / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return directory


@pytest.fixture
def no_bundled_ui(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", Path("/nonexistent/qdash/web"))


def test_a_checkout_is_found_next_to_its_package(tmp_path: Path) -> None:
    root = _checkout(tmp_path / "repo")
    assert server.checkout_root(root / "src" / "qdash") == root
    assert server.checkout_ui_dir(root) == (root / "ui" / "dist").resolve()


def test_this_test_run_comes_from_a_checkout() -> None:
    root = server.checkout_root()
    assert root is not None
    assert (root / "src" / "qdash" / "runtime" / "server.py").is_file()


@pytest.mark.parametrize(
    "package",
    [
        "site-packages/qdash",
        "repo/lib/qdash",
        "repo/src/other",
    ],
)
def test_an_installed_package_is_not_a_checkout(tmp_path: Path, package: str) -> None:
    _checkout(tmp_path / "repo")
    (tmp_path / package).mkdir(parents=True, exist_ok=True)
    assert server.checkout_root(tmp_path / package) is None


def test_another_project_is_not_a_qdash_checkout(tmp_path: Path) -> None:
    root = _checkout(tmp_path / "repo", name="something-else")
    assert server.checkout_root(root / "src" / "qdash") is None


def test_a_checkout_of_the_former_qdash_distribution_name_is_not_used(tmp_path: Path) -> None:
    root = _checkout(tmp_path / "repo", name="qdash")
    assert server.checkout_root(root / "src" / "qdash") is None


def test_a_checkout_without_a_ui_project_is_not_used(tmp_path: Path) -> None:
    root = _checkout(tmp_path / "repo")
    (root / "ui" / "package.json").unlink()
    assert server.checkout_root(root / "src" / "qdash") is None


def test_an_unbuilt_checkout_has_no_ui(tmp_path: Path) -> None:
    assert server.checkout_ui_dir(_checkout(tmp_path / "repo", built=False)) is None


def test_a_dist_link_out_of_the_checkout_is_refused(tmp_path: Path) -> None:
    root = _checkout(tmp_path / "repo", built=False)
    outside = _built(tmp_path / "elsewhere")
    (root / "ui" / "dist").symlink_to(outside, target_is_directory=True)
    assert server.checkout_ui_dir(root) is None


def _checkout_with_linked_ui(tmp_path: Path) -> Path:
    """A checkout whose ``ui`` links to an outside directory holding a valid built ``dist``."""
    root = tmp_path / "repo"
    (root / "src" / "qdash").mkdir(parents=True)
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    outside = tmp_path / "outside"
    _built(outside / "dist")
    (outside / "package.json").write_text("{}", encoding="utf-8")
    (root / "ui").symlink_to(outside, target_is_directory=True)
    return root


def test_a_ui_link_out_of_the_checkout_is_refused(tmp_path: Path) -> None:
    root = _checkout_with_linked_ui(tmp_path)
    assert server.checkout_root(root / "src" / "qdash") == root
    assert server.checkout_ui_dir(root) is None


@pytest.mark.usefixtures("no_bundled_ui")
def test_a_ui_link_out_of_the_checkout_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _checkout_with_linked_ui(tmp_path)
    monkeypatch.setattr(server, "_QDASH_PACKAGE_DIR", root / "src" / "qdash")
    assert server.resolve_ui_dir(ServerOptions()) is None
    with pytest.raises(ServerOptionsError, match="--ui needs a built UI"):
        server.resolve_ui_dir(ServerOptions(ui=True))


def test_an_index_link_out_of_the_checkout_is_refused(tmp_path: Path) -> None:
    root = _checkout(tmp_path / "repo", built=False)
    (tmp_path / "secret.html").write_text("secret", encoding="utf-8")
    (root / "ui" / "dist").mkdir()
    (root / "ui" / "dist" / "index.html").symlink_to(tmp_path / "secret.html")
    assert server.checkout_ui_dir(root) is None


@pytest.mark.usefixtures("no_bundled_ui")
def test_the_checkout_ui_is_the_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _checkout(tmp_path / "repo")
    monkeypatch.setattr(server, "_QDASH_PACKAGE_DIR", root / "src" / "qdash")
    assert server.resolve_ui_dir(ServerOptions()) == (root / "ui" / "dist").resolve()
    assert server.resolve_ui_dir(ServerOptions(ui=True)) == (root / "ui" / "dist").resolve()


@pytest.mark.usefixtures("no_bundled_ui")
def test_without_any_ui_the_api_is_served_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _checkout(tmp_path / "repo", built=False)
    monkeypatch.setattr(server, "_QDASH_PACKAGE_DIR", root / "src" / "qdash")
    assert server.resolve_ui_dir(ServerOptions()) is None
    with pytest.raises(ServerOptionsError, match="--ui needs a built UI"):
        server.resolve_ui_dir(ServerOptions(ui=True))


def test_precedence_is_ui_dir_then_bundled_then_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _checkout(tmp_path / "repo")
    explicit = _built(tmp_path / "explicit")
    bundled = _built(tmp_path / "bundled")
    monkeypatch.setattr(server, "_QDASH_PACKAGE_DIR", root / "src" / "qdash")
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", bundled)

    assert server.resolve_ui_dir(ServerOptions(ui_dir=explicit)) == explicit.resolve()
    assert server.resolve_ui_dir(ServerOptions()) == bundled
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", tmp_path / "missing")
    assert server.resolve_ui_dir(ServerOptions()) == (root / "ui" / "dist").resolve()
    assert server.resolve_ui_dir(ServerOptions(ui=False)) is None
