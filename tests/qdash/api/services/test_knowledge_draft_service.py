"""Tests for task-knowledge drafts: a zipped task directory, stored per project."""

from __future__ import annotations

import base64
import hashlib
import io
import zipfile
from typing import TYPE_CHECKING

import pytest
from fastapi import HTTPException

from qdash.api.services import knowledge_draft_service as kds
from qdash.datamodel import task_knowledge as tk
from tests.qdash.api._knowledge_drafts import GENERATOR, INDEX, PNG, RABI, make_zip

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def config_dir(
    isolated_config_caches: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """A config root whose task-knowledge checkout holds only the generator."""
    repo = tmp_path / "config" / "task-knowledge"
    repo.mkdir(parents=True)
    (repo / "generate.py").write_text(GENERATOR, encoding="utf-8")
    monkeypatch.setattr(
        "qdash.common.config.loader.ConfigLoader.get_config_dir",
        classmethod(lambda cls: tmp_path / "config"),
    )
    monkeypatch.setattr(tk, "_REGISTRY_CACHE", (None, {}))
    return repo


@pytest.fixture
def store(tmp_path: Path, config_dir: Path) -> kds.KnowledgeDraftStore:
    return kds.KnowledgeDraftStore(tmp_path / "calib_data")


def test_a_task_directory_is_stored_under_the_project_by_its_hash(
    store: kds.KnowledgeDraftStore, tmp_path: Path
) -> None:
    data = make_zip(RABI)

    draft = store.create("proj-1", data, filename="rabi.zip", uploaded_by="alice")

    assert draft.draft_id == hashlib.sha256(data).hexdigest()
    assert draft.task_name == "CheckRabi"
    assert (draft.filename, draft.uploaded_by) == ("rabi.zip", "alice")
    assert draft.warnings == []
    stored = tmp_path / "calib_data" / "projects" / "proj-1" / "knowledge-drafts" / draft.draft_id
    assert (stored / "draft.zip").read_bytes() == data
    assert (stored / "task" / "CheckRabi" / "task.md").is_file()
    assert [e.id for e in draft.knowledge.examples] == ["short"]
    assert draft.knowledge.reference().statuses["SUCCESS"] == "a damped cosine"
    # Figures resolve inside the draft, not the shared repository.
    loaded = draft.knowledge.load_figure_base64("examples/short.png")
    assert loaded == (base64.b64encode(PNG).decode("ascii"), "image/png")


def test_a_flat_zip_is_named_after_its_h1(store: kds.KnowledgeDraftStore) -> None:
    draft = store.create(
        "proj-1", make_zip({"task.md": INDEX}), filename="flat.zip", uploaded_by="alice"
    )

    assert draft.task_name == "CheckRabi"
    assert draft.warnings == []
    task_dir = draft.knowledge.task_dir()
    assert task_dir is not None
    assert task_dir.name == "CheckRabi"


def test_a_legacy_index_zip_remains_readable(store: kds.KnowledgeDraftStore) -> None:
    draft = store.create(
        "proj-1",
        make_zip({"CheckRabi/index.md": INDEX}),
        filename="legacy.zip",
        uploaded_by="alice",
    )

    assert draft.task_name == "CheckRabi"
    assert draft.warnings == []


def test_the_generators_warnings_are_kept(store: kds.KnowledgeDraftStore) -> None:
    draft = store.create(
        "proj-1", make_zip({"Rabi/task.md": INDEX}), filename="rabi.zip", uploaded_by="alice"
    )

    assert draft.task_name == "CheckRabi"
    assert draft.warnings == ["/Rabi: H1 'CheckRabi' differs from the directory name"]


def test_the_same_zip_is_the_same_draft(store: kds.KnowledgeDraftStore) -> None:
    data = make_zip(RABI)
    first = store.create("proj-1", data, filename="rabi.zip", uploaded_by="alice")

    again = store.create("proj-1", data, filename="copy.zip", uploaded_by="bob")

    assert again.draft_id == first.draft_id
    assert (again.filename, again.uploaded_by) == ("rabi.zip", "alice")
    assert store.get("proj-1", first.draft_id).task_name == "CheckRabi"


def test_drafts_are_scoped_to_their_project(store: kds.KnowledgeDraftStore) -> None:
    draft = store.create("proj-1", make_zip(RABI), filename="rabi.zip", uploaded_by="alice")

    with pytest.raises(HTTPException) as exc_info:
        store.get("proj-2", draft.draft_id)
    assert exc_info.value.status_code == 404
    with pytest.raises(HTTPException) as exc_info:
        store.get("proj-1", "../" + draft.draft_id)
    assert exc_info.value.status_code == 404


@pytest.mark.parametrize(
    ("data", "detail"),
    [
        (b"not a zip", "not a zip file"),
        (make_zip({"CheckRabi/task.md": INDEX, "../evil.md": "x"}), "inside the task directory"),
        (make_zip({"/abs/task.md": INDEX}), "inside the task directory"),
        (make_zip({"CheckRabi/task.md": INDEX, "CheckRabi/run.py": "x"}), "files are allowed"),
        (make_zip({"CheckRabi/task.md": INDEX}, links=("CheckRabi/link.md",)), "links"),
        (make_zip({"A/task.md": INDEX, "B/task.md": INDEX}), "one task directory"),
        (make_zip({"CheckRabi/notes.md": "x"}), "task.md is missing"),
        (make_zip({"task.md": "no title"}), "could not be read as task knowledge"),
    ],
    # Zip bytes embed timestamps; stable ids keep pytest-xdist workers' collections equal.
    ids=[
        "not-a-zip",
        "parent-path",
        "absolute-path",
        "disallowed-file",
        "symlink",
        "two-task-dirs",
        "missing-task-md",
        "unreadable-task-md",
    ],
)
def test_unusable_zips_are_rejected(
    store: kds.KnowledgeDraftStore, data: bytes, detail: str, tmp_path: Path
) -> None:
    with pytest.raises(HTTPException) as exc_info:
        store.create("proj-1", data, filename="bad.zip", uploaded_by="alice")

    assert exc_info.value.status_code == 400
    assert detail in str(exc_info.value.detail)
    drafts_dir = tmp_path / "calib_data" / "projects" / "proj-1" / "knowledge-drafts"
    assert not drafts_dir.exists() or list(drafts_dir.iterdir()) == []


def test_archive_noise_is_ignored(store: kds.KnowledgeDraftStore) -> None:
    files: dict[str, bytes | str] = {
        **RABI,
        "__MACOSX/CheckRabi/._task.md": "x",
        "CheckRabi/.DS_Store": "x",
    }

    draft = store.create("proj-1", make_zip(files), filename="mac.zip", uploaded_by="alice")

    assert draft.task_name == "CheckRabi"


def test_size_limits_apply_to_the_zip_and_what_it_expands_to(
    store: kds.KnowledgeDraftStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = make_zip({"CheckRabi/task.md": INDEX + "x" * 4096})
    monkeypatch.setattr(kds, "MAX_ZIP_BYTES", len(data) - 1)
    with pytest.raises(HTTPException, match="exceeds"):
        store.create("proj-1", data, filename="big.zip", uploaded_by="alice")

    monkeypatch.setattr(kds, "MAX_ZIP_BYTES", 20 * 2**20)
    monkeypatch.setattr(kds, "MAX_EXTRACTED_BYTES", 1024)
    with pytest.raises(HTTPException, match="expands to more than"):
        store.create("proj-1", data, filename="big.zip", uploaded_by="alice")


def test_without_a_generator_the_built_in_reader_parses_the_draft(
    store: kds.KnowledgeDraftStore, config_dir: Path
) -> None:
    (config_dir / "generate.py").unlink()
    files = {
        "CheckRabi/task.md": INDEX,
        "CheckRabi/examples/short.md": (
            "# Short decay\n\n- outcome: suboptimal\n\n![fit](short.png)\n\nThe decay is too fast.\n"
        ),
        "CheckRabi/examples/short.png": PNG,
    }

    draft = store.create("proj-1", make_zip(files), filename="rabi.zip", uploaded_by="alice")

    assert draft.task_name == "CheckRabi"
    assert [e.figures[0].path for e in draft.knowledge.examples] == ["examples/short.png"]
    assert draft.knowledge.load_figure("examples/short.png") == (PNG, "image/png")


def test_a_broken_generator_is_a_503(store: kds.KnowledgeDraftStore, config_dir: Path) -> None:
    (config_dir / "generate.py").write_text(
        "def parse_task_dir(task_dir, category=''):\n    return {'schema_version': 2}\n",
        encoding="utf-8",
    )

    with pytest.raises(HTTPException) as exc_info:
        store.create("proj-1", make_zip(RABI), filename="rabi.zip", uploaded_by="alice")

    assert exc_info.value.status_code == 503


def test_a_downloaded_task_archive_uploads_as_the_same_knowledge(
    store: kds.KnowledgeDraftStore, tmp_path: Path
) -> None:
    task_dir = tmp_path / "repo" / "one_qubit_coarse" / "CheckRabi"
    (task_dir / "examples").mkdir(parents=True)
    (task_dir / "task.md").write_text(INDEX, encoding="utf-8")
    (task_dir / "examples" / "short.md").write_text("The decay is too fast.", encoding="utf-8")
    (task_dir / "examples" / "short.png").write_bytes(PNG)
    # Left out of the archive: files a draft may not hold, dotfiles, links.
    (task_dir / "generate_figure.py").write_text("print()", encoding="utf-8")
    (task_dir / ".DS_Store").write_bytes(b"x")
    (task_dir / "linked.md").symlink_to(tmp_path / "repo")

    data = kds.task_archive(task_dir)

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert sorted(archive.namelist()) == [
            "CheckRabi/examples/short.md",
            "CheckRabi/examples/short.png",
            "CheckRabi/task.md",
        ]
    draft = store.create("proj-1", data, filename="CheckRabi.zip", uploaded_by="alice")
    assert draft.warnings == []
    assert [e.id for e in draft.knowledge.examples] == ["short"]


def test_a_drafts_archive_is_the_upload_under_its_file_name(
    store: kds.KnowledgeDraftStore,
) -> None:
    data = make_zip(RABI)
    draft = store.create("proj-1", data, filename="dir/rabi.zip", uploaded_by="alice")

    path, name = store.archive("proj-1", draft.draft_id)

    assert path.read_bytes() == data
    assert name == "rabi.zip"
    unnamed = store.create("proj-1", make_zip({"task.md": INDEX}), filename="", uploaded_by="a")
    assert store.archive("proj-1", unnamed.draft_id)[1] == "CheckRabi.zip"
    with pytest.raises(HTTPException) as exc_info:
        store.archive("proj-2", draft.draft_id)
    assert exc_info.value.status_code == 404


def test_the_generators_versioned_public_parser_is_preferred(
    store: kds.KnowledgeDraftStore, config_dir: Path
) -> None:
    # A checkout with parse_task_dir: QDash uses it and its warnings, not the private function.
    (config_dir / "generate.py").write_text(
        GENERATOR
        + """

def parse_task_dir(task_dir, category=""):
    entry = _parse_task(task_dir, category)
    return {"schema_version": 1, "entry": entry, "warnings": ["from the public parser"]}
""",
        encoding="utf-8",
    )

    draft = store.create("proj-1", make_zip(RABI), filename="rabi.zip", uploaded_by="alice")

    assert draft.warnings == ["from the public parser"]


def test_a_public_parser_tuple_from_an_older_checkout_still_loads(
    store: kds.KnowledgeDraftStore, config_dir: Path
) -> None:
    (config_dir / "generate.py").write_text(
        GENERATOR
        + """

def parse_task_dir(task_dir, category=""):
    return _parse_task(task_dir, category), ["from the tuple parser"]
""",
        encoding="utf-8",
    )

    draft = store.create("proj-1", make_zip(RABI), filename="rabi.zip", uploaded_by="alice")

    assert draft.warnings == ["from the tuple parser"]
