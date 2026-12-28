"""The managed children's QDASH_PORT, UI_PORT, and CONFIG_PATH, used by links and the demo chip.

``settings.public_url`` builds ``qdash_ui_url`` from ``QDASH_PORT``, else the legacy ``UI_PORT``,
whose default is the Compose UI port 5714; ``flow_run_url`` goes to ``QDASH_PREFECT_PUBLIC_URL`` (see ``test_local.py``). A managed instance serves the UI from the API's own port,
or the managed Vite of ``--dev`` from a checkout, so the children get that port, unless the
operator chose ``UI_PORT`` (without ``QDASH_PORT``) or ``CLIENT_URL``, or ``--dev`` without a
managed Vite leaves it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from qdash.runtime.config_view import settings_from
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import ports as local_ports
from qdash.runtime.local import runner as local
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.server import ServerOptions

CREDENTIALS = MongoCredentials("qdash-local", "not-a-real-password")


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "QDASH_PORT",
        "API_PORT",
        "UI_PORT",
        "CLIENT_URL",
        "QUBEX_CONFIG_PATH",
        "CONFIG_PATH",
        "DEFAULT_BACKEND",
    ):
        monkeypatch.delenv(name, raising=False)


def _plan(tmp_path: Path, api: int = 5715) -> Plan:
    return Plan(
        layout=InstanceLayout(tmp_path / "home"),
        ports=Ports(api=api, prefect=14200, mongo=17018),
        mongod=Path("/opt/mongodb/bin/mongod"),
        mongod_version="9.0.8",
        credentials=CREDENTIALS,
        ui_dir=None,
    )


def _envs(plan: Plan, server: ServerOptions, options: LocalOptions | None = None) -> list[Any]:
    return [step.env for step in local_plan.build_steps(plan, server, options or LocalOptions())]


def test_managed_children_link_to_the_api_port(tmp_path: Path) -> None:
    for env in _envs(_plan(tmp_path), ServerOptions()):
        assert env["UI_PORT"] == env["QDASH_PORT"] == "5715"


def test_a_qdash_port_replaces_a_legacy_ui_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Compose .env read with --env-file: QDASH_PORT chose ports.api, UI_PORT is the old name.
    monkeypatch.setenv("QDASH_PORT", "5714")
    monkeypatch.setenv("UI_PORT", "5714")
    plan = _plan(tmp_path, api=5714)
    for env in _envs(plan, ServerOptions()):
        assert env["QDASH_PORT"] == env["UI_PORT"] == "5714"
    monkeypatch.setenv("UI_PORT", "8080")
    env = local.service_env(plan.layout, plan.ports, None, proxy=True)
    assert env["QDASH_PORT"] == env["UI_PORT"] == "5714"
    assert settings_from(env).public_url == "http://127.0.0.1:5714"


def test_an_inherited_qdash_port_follows_the_port_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `--port 6000` wins over QDASH_PORT, and the links follow the port actually served.
    monkeypatch.setenv("QDASH_PORT", "5714")
    plan = _plan(tmp_path, api=6000)
    env = local.service_env(plan.layout, plan.ports, None, proxy=True)
    assert env["QDASH_PORT"] == "6000"
    assert settings_from(env).public_url == "http://127.0.0.1:6000"


def test_a_fallback_api_port_reaches_the_links(tmp_path: Path) -> None:
    ports, notices = local_ports.avoid_busy_defaults(
        Ports(5715, 4200, 27018), set(), in_use=lambda port: port == 5715
    )
    assert ports.api == 5716
    assert notices

    plan = _plan(tmp_path, api=ports.api)
    for env in _envs(plan, ServerOptions(), LocalOptions(demo=True)):
        assert env["UI_PORT"] == "5716"


@pytest.mark.parametrize(
    ("name", "value"), [("UI_PORT", "8080"), ("CLIENT_URL", "https://qdash.example")]
)
def test_an_explicit_ui_port_or_client_url_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    for env in _envs(_plan(tmp_path), ServerOptions()):
        assert env[name] == value
        if name == "CLIENT_URL":
            assert "UI_PORT" not in env


def test_a_blank_ui_port_is_replaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UI_PORT", "  ")
    plan = _plan(tmp_path)
    env = local.service_env(plan.layout, plan.ports, None)
    assert env["UI_PORT"] == "5715"


def test_dev_leaves_ui_port_to_the_vite_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QDASH_PORT", "5715")
    for env in _envs(_plan(tmp_path), ServerOptions(dev=True)):
        assert "UI_PORT" not in env
        assert "QDASH_PORT" not in env
    monkeypatch.delenv("QDASH_PORT")
    monkeypatch.setenv("UI_PORT", "5800")
    for env in _envs(_plan(tmp_path), ServerOptions(dev=True)):
        assert env["UI_PORT"] == "5800"


def test_links_follow_the_managed_vite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = replace(
        _plan(tmp_path),
        ports=Ports(api=15715, prefect=14200, mongo=17018, ui_dev=15713),
        ui_checkout=tmp_path / "checkout",
    )
    for env in _envs(plan, ServerOptions(dev=True)):
        assert env["UI_PORT"] == "15713"
    monkeypatch.setenv("UI_PORT", "5800")
    for env in _envs(plan, ServerOptions(dev=True)):
        assert env["UI_PORT"] == "5800"


def test_the_configuration_tree_lives_in_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(tmp_path)
    for env in _envs(plan, ServerOptions(), LocalOptions(demo=True)):
        assert env["QUBEX_CONFIG_PATH"] == str(plan.layout.config_tree_dir)
        assert env["CONFIG_PATH"] == str(plan.layout.config_tree_dir)
    plan.layout.create()
    assert plan.layout.config_tree_dir.is_dir()

    monkeypatch.setenv("QUBEX_CONFIG_PATH", "/lab/qubex-config")
    env = local.service_env(plan.layout, plan.ports, None)
    assert env["QUBEX_CONFIG_PATH"] == env["CONFIG_PATH"] == "/lab/qubex-config"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ({"QUBEX_CONFIG_PATH": "/lab/new", "CONFIG_PATH": "/lab/old"}, "/lab/new"),
        ({"CONFIG_PATH": "/lab/old"}, "/lab/old"),
        ({"QUBEX_CONFIG_PATH": " ", "CONFIG_PATH": "/lab/old"}, "/lab/old"),
    ],
    ids=["canonical-wins", "legacy-only", "blank-canonical"],
)
def test_the_tree_variable_wins_over_its_legacy_name(
    tmp_path: Path, given: dict[str, str], expected: str
) -> None:
    """Both names reach the services with one value, so a plugin reading either agrees."""
    plan = _plan(tmp_path)
    env = local.service_env(plan.layout, plan.ports, None, given)
    assert env["QUBEX_CONFIG_PATH"] == env["CONFIG_PATH"] == expected


def test_an_existing_legacy_tree_beats_a_missing_canonical_one(tmp_path: Path) -> None:
    """As in the plugins' resolver: the first variable naming a directory wins."""
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    plan = _plan(tmp_path)
    given = {"QUBEX_CONFIG_PATH": str(tmp_path / "missing"), "CONFIG_PATH": str(legacy)}
    env = local.service_env(plan.layout, plan.ports, None, given)
    assert env["QUBEX_CONFIG_PATH"] == env["CONFIG_PATH"] == str(legacy)


def test_an_existing_canonical_tree_beats_an_existing_legacy_one(tmp_path: Path) -> None:
    canonical, legacy = tmp_path / "canonical", tmp_path / "legacy"
    canonical.mkdir()
    legacy.mkdir()
    plan = _plan(tmp_path)
    given = {"QUBEX_CONFIG_PATH": str(canonical), "CONFIG_PATH": str(legacy)}
    env = local.service_env(plan.layout, plan.ports, None, given)
    assert env["QUBEX_CONFIG_PATH"] == env["CONFIG_PATH"] == str(canonical)


def test_an_isolated_demo_drops_both_tree_variables(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    given = {"QUBEX_CONFIG_PATH": "/lab/new", "CONFIG_PATH": "/lab/old"}
    env = local.service_env(plan.layout, plan.ports, None, given, isolated_demo=True)
    assert env["QUBEX_CONFIG_PATH"] == env["CONFIG_PATH"] == str(plan.layout.config_tree_dir)


def test_demo_makes_the_emulator_the_default_backend(tmp_path: Path) -> None:
    steps = local_plan.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions(demo=True))
    by_name = {step.name: step.env for step in steps}
    assert by_name["QDash API/UI"]["DEFAULT_BACKEND"] == "qubex_emulator"
    assert by_name["QDash worker"]["DEFAULT_BACKEND"] == "qubex_emulator"
    assert "DEFAULT_BACKEND" not in by_name["MongoDB"]
