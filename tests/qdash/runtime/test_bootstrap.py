"""The first-run setup of a managed local instance, on the in-memory MongoDB.

An empty database gets the ``admin`` user, its ``Local`` project, and a ``0600`` credentials
file; any existing user turns the admin setup off, except the local admin an interrupted run
left without its project. ``--demo`` adds the demo chip on ``qubex_emulator``, its directory in
the configuration tree, and the task definitions without touching what exists. The password
never reaches stdout, stderr, the logs, or the report.

The demo tests need the ``qdash-qubex-emulator`` plugin; the Core-only environment of
``mise run setup`` lacks it, so they are skipped there and checked to refuse instead.
"""

from __future__ import annotations

import importlib.util
import json
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from qdash.runtime import bootstrap
from qdash.runtime.bootstrap import (
    DEMO_BACKEND,
    DEMO_CHIP_ID,
    AdminCredentials,
    BootstrapError,
    read_admin_credentials,
    run_bootstrap,
    write_admin_credentials,
)

if TYPE_CHECKING:
    from pathlib import Path

HAS_EMULATOR = importlib.util.find_spec("qdash_qubex_emulator") is not None
needs_emulator = pytest.mark.skipif(
    not HAS_EMULATOR, reason="needs the qdash-qubex-emulator plugin (qdash-app[emulator])"
)
DEMO_CASES = [False, pytest.param(True, marks=needs_emulator)]


@pytest.fixture
def config_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The configuration tree ``qdash server start`` names in ``CONFIG_PATH``."""
    tree = tmp_path / "home" / "data" / "plugins" / "qubex"
    tree.mkdir(parents=True)
    monkeypatch.setenv("CONFIG_PATH", str(tree))
    return tree


@pytest.fixture
def credentials_file(
    tmp_path: Path, init_db: Any, config_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    for name in ("QDASH_ADMIN_USERNAME", "QDASH_ADMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "home" / "config" / "admin-credentials.json"


def _demo_tasks() -> list[str]:
    from qdash.common.config.plugins import get_tasks

    return sorted(get_tasks(DEMO_BACKEND))


def _users() -> list[Any]:
    from qdash.dbmodel.identity.user import UserDocument

    return UserDocument.find({}).run()


def _insert_user(username: str) -> Any:
    from qdash.datamodel.system_info import SystemInfoModel
    from qdash.datamodel.user import generate_user_id
    from qdash.dbmodel.identity.user import UserDocument

    return UserDocument(
        user_id=generate_user_id(),
        username=username,
        hashed_password="x",
        access_token="token",
        system_info=SystemInfoModel(),
    ).insert()


def test_an_empty_database_gets_an_admin_a_project_and_a_private_login(
    credentials_file: Path,
) -> None:
    from qdash.api.lib.auth import verify_password
    from qdash.dbmodel.identity.project import ProjectDocument

    report = run_bootstrap(credentials_file, environ={})

    [user] = _users()
    assert user.username == "admin"
    assert user.system_role == "admin"
    assert credentials_file.stat().st_mode & 0o777 == 0o600
    assert credentials_file.parent.stat().st_mode & 0o777 == 0o700
    stored = json.loads(credentials_file.read_text(encoding="utf-8"))
    assert stored["username"] == "admin"
    assert len(stored["password"]) >= 24
    assert verify_password(stored["password"], user.hashed_password)
    [project] = ProjectDocument.find({}).run()
    assert project.name == "Local"
    assert project.owner_username == "admin"
    assert user.default_project_id == project.project_id
    assert report.project_id == project.project_id
    assert str(credentials_file) in report.admin


def test_the_setup_is_idempotent(credentials_file: Path) -> None:
    from qdash.dbmodel.identity.project import ProjectDocument

    run_bootstrap(credentials_file, environ={})
    login = credentials_file.read_text(encoding="utf-8")

    again = run_bootstrap(credentials_file, environ={})

    assert again.admin == "skipped (users already exist)"
    assert len(_users()) == 1
    assert len(ProjectDocument.find({}).run()) == 1
    assert credentials_file.read_text(encoding="utf-8") == login


def test_an_existing_user_turns_the_admin_setup_off(credentials_file: Path) -> None:
    _insert_user("alice")

    report = run_bootstrap(credentials_file, environ={})

    assert report.admin == "skipped (users already exist)"
    assert [user.username for user in _users()] == ["alice"]
    assert not credentials_file.exists()


def test_an_admin_another_process_creates_meanwhile_is_kept(
    credentials_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.dbmodel.identity.project import ProjectDocument
    from qdash.repository.user import MongoUserRepository

    _insert_user("admin")
    [before] = _users()
    monkeypatch.setattr(MongoUserRepository, "count", lambda _self: 0)

    report = run_bootstrap(credentials_file, environ={})

    assert report.admin == "skipped ('admin' already exists)"
    assert report.project_id is None
    [user] = _users()
    assert user.model_dump() == before.model_dump()
    assert ProjectDocument.find({}).run() == []


def test_an_environment_admin_is_left_to_the_api(credentials_file: Path) -> None:
    environ = {"QDASH_ADMIN_USERNAME": "root", "QDASH_ADMIN_PASSWORD": "from-env"}

    report = run_bootstrap(credentials_file, environ=environ)

    assert "QDASH_ADMIN_USERNAME" in report.admin
    assert _users() == []
    assert not credentials_file.exists()


def test_an_environment_username_alone_turns_the_admin_setup_off(
    credentials_file: Path,
) -> None:
    report = run_bootstrap(credentials_file, environ={"QDASH_ADMIN_USERNAME": "root"})

    assert "QDASH_ADMIN_USERNAME" in report.admin
    assert _users() == []
    assert not credentials_file.exists()


def _fail_once(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
    """Make ``owner.name`` raise on its first call only, like a run killed at that point."""
    original = getattr(owner, name)
    calls: list[None] = []

    def flaky(*args: Any, **kwargs: Any) -> Any:
        if not calls:
            calls.append(None)
            raise RuntimeError(f"interrupted in {name}")
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, flaky)


def _assert_linked_local_project(report: Any) -> Any:
    from qdash.dbmodel.identity.project import ProjectDocument
    from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument

    [user] = _users()
    [project] = ProjectDocument.find({}).run()
    assert project.name == "Local"
    assert user.default_project_id == project.project_id == report.project_id
    [membership] = ProjectMembershipDocument.find({"project_id": project.project_id}).run()
    assert (membership.username, membership.role, membership.status) == (
        "admin",
        "owner",
        "active",
    )
    return project


@pytest.mark.parametrize("demo", DEMO_CASES)
@pytest.mark.parametrize("step", ["create_project", "set_user_default_project"])
def test_an_interrupted_setup_is_completed_on_retry(
    credentials_file: Path, monkeypatch: pytest.MonkeyPatch, step: str, *, demo: bool
) -> None:
    from qdash.api.services.project_service import ProjectService

    _fail_once(monkeypatch, ProjectService, step)
    with pytest.raises(RuntimeError, match="interrupted"):
        run_bootstrap(credentials_file, demo=demo, environ={})
    [user] = _users()
    assert user.default_project_id is None

    report = run_bootstrap(credentials_file, demo=demo, environ={})

    assert report.admin.startswith("completed 'admin'")
    project = _assert_linked_local_project(report)
    if demo:
        assert [chip.project_id for chip in _chips()] == [project.project_id]
    assert run_bootstrap(credentials_file, environ={}).admin == "skipped (users already exist)"


def test_a_project_left_without_its_owner_membership_is_reused(
    credentials_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run killed between the project insert and the membership write leaves both gaps."""
    from qdash.api.services.project_service import ProjectService
    from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument

    _fail_once(monkeypatch, ProjectService, "set_user_default_project")
    with pytest.raises(RuntimeError, match="interrupted"):
        run_bootstrap(credentials_file, environ={})
    ProjectMembershipDocument.get_collection().delete_many({})

    _assert_linked_local_project(run_bootstrap(credentials_file, environ={}))


def test_an_admin_the_login_file_does_not_match_is_never_touched(
    credentials_file: Path,
) -> None:
    from qdash.api.lib.auth import get_password_hash
    from qdash.dbmodel.identity.project import ProjectDocument

    write_admin_credentials(credentials_file, AdminCredentials("admin", "stale-password"))
    user = _insert_user("admin")
    user.system_role = "admin"
    user.hashed_password = get_password_hash("the-operators-password")
    user.save()

    report = run_bootstrap(credentials_file, demo=True, environ={})

    assert report.admin == "skipped (users already exist)"
    assert ProjectDocument.find({}).run() == []
    [stored] = _users()
    assert stored.default_project_id is None
    assert _chips() == []


def test_a_kept_login_file_is_reused_not_replaced(credentials_file: Path) -> None:
    from qdash.api.lib.auth import verify_password

    write_admin_credentials(credentials_file, AdminCredentials("admin", "kept-password-123"))
    before = credentials_file.read_text(encoding="utf-8")

    run_bootstrap(credentials_file, environ={})

    [user] = _users()
    assert verify_password("kept-password-123", user.hashed_password)
    assert credentials_file.read_text(encoding="utf-8") == before


def test_a_broken_login_file_is_an_error_not_overwritten(credentials_file: Path) -> None:
    credentials_file.parent.mkdir(parents=True)
    credentials_file.write_text("not json", encoding="utf-8")

    with pytest.raises(BootstrapError, match="not a valid"):
        run_bootstrap(credentials_file, environ={})
    assert credentials_file.read_text(encoding="utf-8") == "not json"
    assert _users() == []


def test_the_login_file_is_never_replaced(tmp_path: Path) -> None:
    path = tmp_path / "admin-credentials.json"
    write_admin_credentials(path, AdminCredentials("admin", "first"))
    with pytest.raises(FileExistsError):
        write_admin_credentials(path, AdminCredentials("admin", "second"))
    loaded = read_admin_credentials(path)
    assert loaded == AdminCredentials("admin", "first")
    assert "first" not in repr(loaded)


@pytest.mark.parametrize("demo", DEMO_CASES)
def test_the_password_never_reaches_the_output_or_the_logs(
    credentials_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    *,
    demo: bool,
) -> None:
    monkeypatch.setattr("qdash.api.db.session.init_db", lambda: None)
    caplog.set_level(logging.DEBUG)

    argv = ["--credentials-file", str(credentials_file), *(["--demo"] if demo else [])]
    status = bootstrap.main(argv)

    assert status == 0
    password = json.loads(credentials_file.read_text(encoding="utf-8"))["password"]
    captured = capsys.readouterr()
    assert "Local admin: created 'admin'" in captured.out
    assert password not in captured.out
    assert password not in captured.err
    assert password not in caplog.text


def _chips() -> list[Any]:
    from qdash.dbmodel.hardware.chip import ChipDocument

    return ChipDocument.find({}).run()


@needs_emulator
def test_demo_adds_the_chip_backend_and_tasks_to_the_local_project(
    credentials_file: Path, config_tree: Path
) -> None:
    from qdash.dbmodel.hardware.backend import BackendDocument
    from qdash.dbmodel.hardware.qubit import QubitDocument
    from qdash.dbmodel.hardware.task import TaskDocument

    report = run_bootstrap(credentials_file, demo=True, environ={})

    [chip] = _chips()
    assert (chip.chip_id, chip.project_id, chip.topology_id, chip.size) == (
        DEMO_CHIP_ID,
        report.project_id,
        "square-lattice-mux-16",
        16,
    )
    assert len(QubitDocument.find({"chip_id": DEMO_CHIP_ID}).run()) == 16
    [backend] = BackendDocument.find({"project_id": report.project_id}).run()
    assert backend.name == DEMO_BACKEND
    tasks = TaskDocument.find({"project_id": report.project_id}).run()
    assert DEMO_BACKEND == "qubex_emulator"
    assert sorted(task.name for task in tasks) == _demo_tasks()
    assert {"QubexEmulatorBringUp", "CheckRabi"} <= {task.name for task in tasks}
    rabi = next(task for task in tasks if task.name == "CheckRabi")
    assert rabi.backend == DEMO_BACKEND
    assert rabi.input_parameters is not None
    assert rabi.input_parameters["control_frequency"]["unit"] == "GHz"
    assert rabi.output_parameters is not None
    assert "rabi_amplitude" in rabi.output_parameters
    chip_dir = config_tree / DEMO_CHIP_ID
    assert (chip_dir / "config" / "wiring.yaml").is_file()
    assert (chip_dir / "params" / "readout_frequency.yaml").is_file()
    assert f"wrote configuration {DEMO_CHIP_ID}/ (qubex_emulator preset)" in report.demo
    assert any("qubex_emulator simulator, no hardware" in line for line in report.lines())


@needs_emulator
@pytest.mark.asyncio
async def test_dev_workflow_is_saved_once_for_all_four_muxes(
    credentials_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.api.adapters.prefect.deployment import PrefectDeploymentClient
    from qdash.dbmodel.execution.flow import FlowDocument

    register = AsyncMock(return_value="test-deployment")
    monkeypatch.setattr(PrefectDeploymentClient, "register", register)
    report = run_bootstrap(credentials_file, demo=True, environ={})
    assert not FlowDocument.find({}).run()
    await bootstrap._save_demo_workflow(report)
    await bootstrap._save_demo_workflow(report)

    register.assert_awaited_once()
    [flow] = FlowDocument.find({}).run()
    assert flow.project_id == report.project_id
    assert flow.name == "qubex_emulator_calibration"
    assert flow.deployment_id == "test-deployment"
    assert flow.backend == DEMO_BACKEND
    assert flow.chip_id == DEMO_CHIP_ID
    assert flow.default_parameters == {
        "chip_id": DEMO_CHIP_ID,
        "backend_name": DEMO_BACKEND,
        "mux_ids": [0, 1, 2, 3],
        "execution_mode": "parallel_by_mux",
    }


@needs_emulator
def test_demo_twice_keeps_the_chip_and_its_calibration_data(
    credentials_file: Path, config_tree: Path
) -> None:
    from qdash.dbmodel.hardware.qubit import QubitDocument
    from qdash.dbmodel.hardware.task import TaskDocument

    first = run_bootstrap(credentials_file, demo=True, environ={})
    qubit = QubitDocument.find_one({"chip_id": DEMO_CHIP_ID, "qid": "0"}).run()
    assert qubit is not None
    qubit.data = {"t1": {"value": 33.3, "unit": "μs"}}
    qubit.save()
    [chip] = _chips()
    wiring = config_tree / DEMO_CHIP_ID / "config" / "wiring.yaml"
    wiring.write_text("edited: true\n", encoding="utf-8")

    second = run_bootstrap(credentials_file, demo=True, environ={})

    assert second.project_id is None, "the admin already exists"
    [kept] = _chips()
    assert kept.system_info.created_at == chip.system_info.created_at
    reread = QubitDocument.find_one({"chip_id": DEMO_CHIP_ID, "qid": "0"}).run()
    assert reread is not None
    assert reread.data["t1"]["value"] == 33.3
    assert len(TaskDocument.find({"project_id": first.project_id}).run()) == len(_demo_tasks())
    assert f"chip {DEMO_CHIP_ID} already exists; kept as it is" in second.demo
    assert f"configuration {DEMO_CHIP_ID}/ already exists; kept as it is" in second.demo
    assert wiring.read_text(encoding="utf-8") == "edited: true\n"


@needs_emulator
def test_demo_never_touches_other_chips_or_task_definitions(credentials_file: Path) -> None:
    from qdash.api.services.chip.initializer import ChipInitializer
    from qdash.datamodel.task import TaskModel
    from qdash.dbmodel.hardware.task import TaskDocument

    project_id = run_bootstrap(credentials_file, environ={}).project_id
    assert project_id is not None
    ChipInitializer.create_chip(
        username="admin", chip_id="lab-chip", size=16, project_id=project_id
    )
    TaskDocument.from_task_model(
        TaskModel(
            project_id=project_id,
            username="admin",
            name="CheckT1",
            backend="qubex",
            description="Hardware T1",
            task_type="qubit",
            input_parameters={},
            output_parameters={},
        ),
        user_id=None,
    ).insert()

    run_bootstrap(credentials_file, demo=True, environ={})

    assert sorted(chip.chip_id for chip in _chips()) == [DEMO_CHIP_ID, "lab-chip"]
    t1 = TaskDocument.find_one({"project_id": project_id, "name": "CheckT1"}).run()
    assert t1 is not None
    assert (t1.backend, t1.description) == ("qubex", "Hardware T1")


@needs_emulator
def test_demo_with_existing_users_uses_the_first_admin_project(credentials_file: Path) -> None:
    from qdash.api.services.project_service import ProjectService
    from qdash.datamodel.user import SystemRole
    from qdash.repository.user import MongoUserRepository

    user = _insert_user("lab-admin")
    user.system_role = SystemRole.ADMIN
    user.save()
    project = ProjectService().create_project(owner_username="lab-admin", name="Lab")
    stored = MongoUserRepository().find_by_username("lab-admin")
    assert stored is not None
    stored.default_project_id = project.project_id
    MongoUserRepository().save(stored)

    report = run_bootstrap(credentials_file, demo=True, environ={})

    assert report.admin == "skipped (users already exist)"
    [chip] = _chips()
    assert chip.project_id == project.project_id


def test_demo_without_an_admin_project_is_skipped(credentials_file: Path) -> None:
    _insert_user("alice")

    report = run_bootstrap(credentials_file, demo=True, environ={})

    assert report.demo == ["skipped (no admin with a default project)"]
    assert _chips() == []


def test_demo_needs_the_emulator_plugin(
    credentials_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.common.plugins.iter_backend_specs", list)

    with pytest.raises(BootstrapError, match=r"requires the qubex_emulator plugin \(install"):
        run_bootstrap(credentials_file, demo=True, environ={})
    assert _chips() == []


@needs_emulator
def test_demo_needs_the_simulator_library(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *args: None if name == "qubex" else find_spec(name, *args),
    )

    problem = bootstrap.demo_backend_problem()

    assert problem is not None
    assert "qdash-qubex-emulator[worker]" in problem


@needs_emulator
def test_demo_backend_is_available_in_the_checkout() -> None:
    assert bootstrap.demo_backend_problem() is None


@pytest.mark.skipif(HAS_EMULATOR, reason="the qdash-qubex-emulator plugin is installed")
def test_core_without_the_emulator_refuses_the_demo(credentials_file: Path) -> None:
    problem = bootstrap.demo_backend_problem()

    assert problem is not None
    assert "install qdash-app[emulator]" in problem
    with pytest.raises(BootstrapError, match=r"requires the qubex_emulator plugin"):
        run_bootstrap(credentials_file, demo=True, environ={})
    assert _chips() == []


@needs_emulator
def test_demo_without_a_configuration_tree_fails_before_the_chip(
    credentials_file: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from qdash_qubex.config import paths

    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing"))
    monkeypatch.setattr(paths, "QUBEX_CONFIG_BASE", tmp_path / "no-container")
    monkeypatch.setattr(paths, "REPO_QUBEX_CONFIG_BASE", tmp_path / "no-repo")

    with pytest.raises(BootstrapError, match=f"cannot write the {DEMO_CHIP_ID} configuration"):
        run_bootstrap(credentials_file, demo=True, environ={})
    assert _chips() == []
