"""The pull request guards against hidden plugin compatibility breaks, run on real git repos.

``check_plugin_sdk_api.py --base-ref`` compares the SDK with the baseline committed at the
base commit, so a pull request cannot hide a break by regenerating ``api_baseline.json``,
and requires the candidate baseline to record the current API exactly.
``check_frozen_plugin_fixtures.py`` refuses any edit to an existing frozen fixture. Each
test builds a throwaway repository in ``tmp_path``; nothing touches the network.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

import qdash.plugin_sdk as sdk

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable
    from types import ModuleType

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
BASELINE = "sdks/plugin-python/api_baseline.json"
FIXTURES = "tests/compatibility/plugins"

Snapshot = dict[str, Any]


def _load_script(module_name: str, filename: str) -> ModuleType:
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        msg = f"cannot load {path}"
        raise ImportError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_script("_qdash_check_plugin_sdk_api", "check_plugin_sdk_api.py")
guard = _load_script("_qdash_check_frozen_plugin_fixtures", "check_frozen_plugin_fixtures.py")


@dataclass
class Repo:
    root: Path

    def git(self, *args: str) -> str:
        done = cast("subprocess.CompletedProcess[str]", checker.run_git(self.root, *args))
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def write(self, relpath: str, text: str) -> Path:
        path = self.root / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_baseline(self, snapshot: Snapshot) -> Path:
        return self.write(BASELINE, checker.render_snapshot(snapshot))

    @property
    def baseline(self) -> Path:
        return self.root / BASELINE

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    created = Repo(tmp_path)
    created.git("init", "-q", "-b", "develop")
    created.git("config", "user.email", "test@example.com")
    created.git("config", "user.name", "Test")
    created.git("config", "commit.gpgsign", "false")
    created.git("config", "core.hooksPath", "/dev/null")
    created.write("README.md", "fixture repository\n")
    return created


@pytest.fixture
def live() -> Snapshot:
    return checker.extract_stable_api_snapshot()


def _run_check(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    current: Snapshot | None,
    *flags: str,
) -> int:
    """Run ``--check`` in ``repo``, with ``current`` standing in for the installed SDK."""
    if current is not None:
        snapshot = copy.deepcopy(current)
        monkeypatch.setattr(checker, "extract_stable_api_snapshot", lambda: snapshot)
    argv = ["--check", "--baseline", str(repo.baseline), "--repo-root", str(repo.root)]
    return cast("int", checker.main([*argv, *flags]))


def _base(repo: Repo, snapshot: Snapshot | None) -> str:
    if snapshot is not None:
        repo.write_baseline(snapshot)
    return repo.commit("base")


def _without_method(snapshot: Snapshot, symbol: str, method: str) -> Snapshot:
    changed = copy.deepcopy(snapshot)
    del changed["symbols"][symbol]["methods"][method]
    return changed


def _with_parameter(snapshot: Snapshot, *, required: bool) -> Snapshot:
    changed = copy.deepcopy(snapshot)
    changed["symbols"]["is_sdk_api_compatible"]["parameters"].append(
        {"kind": "keyword_only", "name": "strict", "required": required}
    )
    return changed


class TestBaseRefApiCheck:
    def test_removing_a_stable_method_fails(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        base = _base(repo, live)
        current = _without_method(live, "BaseBackend", "connect")

        assert _run_check(repo, monkeypatch, current) == 1
        assert _run_check(repo, monkeypatch, current, "--base-ref", base) == 1
        assert "BaseBackend: [removed-method] public method 'connect'" in capsys.readouterr().err

    def test_regenerating_the_baseline_does_not_hide_a_removed_method(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        base = _base(repo, live)
        current = _without_method(live, "BaseBackend", "connect")
        repo.write_baseline(current)

        # Against the regenerated baseline alone the removal is invisible.
        assert _run_check(repo, monkeypatch, current) == 0
        assert _run_check(repo, monkeypatch, current, "--base-ref", base) == 1
        err = capsys.readouterr().err
        assert "against the baseline at" in err
        assert "BaseBackend: [removed-method]" in err
        assert "Regenerating the baseline does not hide a break" in err

    @pytest.mark.parametrize("regenerated", [False, True])
    def test_a_new_required_parameter_fails(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch, regenerated: bool
    ) -> None:
        base = _base(repo, live)
        current = _with_parameter(live, required=True)
        if regenerated:
            repo.write_baseline(current)

        assert _run_check(repo, monkeypatch, current, "--base-ref", base) == 1

    def test_a_new_optional_parameter_must_be_recorded_in_the_baseline(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        base = _base(repo, live)
        current = _with_parameter(live, required=False)

        assert _run_check(repo, monkeypatch, current) == 0
        assert _run_check(repo, monkeypatch, current, "--require-baseline-up-to-date") == 1
        assert _run_check(repo, monkeypatch, current, "--base-ref", base) == 1
        assert "differs for: is_sdk_api_compatible" in capsys.readouterr().err

        repo.write_baseline(current)
        assert _run_check(repo, monkeypatch, current, "--base-ref", base) == 0

    def test_a_new_optional_capability_passes_once_baselined(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = _base(repo, live)
        current = copy.deepcopy(live)
        capability = copy.deepcopy(current["symbols"]["BackendCapability"])
        current["symbols"]["LiveTuningCapability"] = capability
        current["symbols"]["BackendCapability"]["fields"]["live_tuning"] = {
            "default_present": True,
            "init": True,
            "kw_only": True,
            "required": False,
        }

        assert _run_check(repo, monkeypatch, current, "--base-ref", base) == 1
        repo.write_baseline(current)
        assert _run_check(repo, monkeypatch, current, "--base-ref", base) == 0

    def test_experimental_api_changes_are_ignored(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert sdk.get_api_stability("AgentToolContext") == "experimental"
        base = _base(repo, live)
        monkeypatch.setattr(sdk, "AgentToolContext", object())

        assert checker.extract_stable_api_snapshot() == live
        assert _run_check(repo, monkeypatch, None, "--base-ref", base) == 0

    def test_an_internal_refactor_passes(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = _base(repo, live)
        monkeypatch.setattr(
            sdk.BaseBackend, "_refactored_helper", lambda _self: None, raising=False
        )
        monkeypatch.setattr(sdk.BaseBackend.connect, "__doc__", "Reworded docstring.")

        assert _run_check(repo, monkeypatch, None, "--base-ref", base) == 0


class TestBaselineBootstrap:
    def test_a_valid_up_to_date_candidate_bootstraps(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        base = _base(repo, None)
        repo.write_baseline(live)

        assert _run_check(repo, monkeypatch, live, "--base-ref", base) == 0
        assert "has no sdks/plugin-python/api_baseline.json yet" in capsys.readouterr().out

    def test_a_missing_candidate_fails(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = _base(repo, None)

        assert _run_check(repo, monkeypatch, live, "--base-ref", base) == 1

    def test_a_stale_candidate_fails(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        base = _base(repo, None)
        stale = copy.deepcopy(live)
        stale["symbols"].pop("batch_run_stub")
        repo.write_baseline(stale)

        assert _run_check(repo, monkeypatch, live, "--base-ref", base) == 1
        assert "differs for: batch_run_stub" in capsys.readouterr().err


class TestMalformedBaselines:
    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("{not json", "is not valid JSON"),
            ("[]", "is not a JSON object"),
            ('{"schema_version": 2, "sdk_api_version": "1.0.0", "symbols": {}}', "schema_version"),
            ('{"schema_version": 1, "sdk_api_version": "1.0.0", "symbols": []}', "'symbols'"),
            ('{"schema_version": 1, "sdk_api_version": "v1", "symbols": {}}', "sdk_api_version"),
        ],
    )
    def test_a_malformed_base_baseline_fails(
        self,
        repo: Repo,
        live: Snapshot,
        monkeypatch: pytest.MonkeyPatch,
        capsys,
        text: str,
        message: str,
    ) -> None:
        repo.write(BASELINE, text)
        base = repo.commit("malformed base")
        repo.write_baseline(live)

        assert _run_check(repo, monkeypatch, live, "--base-ref", base) == 1
        err = capsys.readouterr().err
        assert message in err
        assert "at " + base[:12] in err

    @pytest.mark.parametrize("text", ["{not json", "[]", '{"schema_version": 2, "symbols": {}}'])
    def test_a_malformed_candidate_fails_without_a_traceback(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch, capsys, text: str
    ) -> None:
        repo.write(BASELINE, text)

        assert _run_check(repo, monkeypatch, live) == 1
        assert capsys.readouterr().err.startswith("check_plugin_sdk_api: ")

    @pytest.mark.parametrize("ref", ["no-such-branch", "0" * 40, "HEAD~5"])
    def test_an_unknown_base_commit_fails(
        self, repo: Repo, live: Snapshot, monkeypatch: pytest.MonkeyPatch, capsys, ref: str
    ) -> None:
        _base(repo, live)

        assert _run_check(repo, monkeypatch, live, "--base-ref", ref) == 1
        assert "is not a commit" in capsys.readouterr().err

    def test_the_committed_baseline_parses_as_a_snapshot(self) -> None:
        path = SCRIPTS.parent / BASELINE
        loaded = checker.load_snapshot(path)

        assert loaded == json.loads(path.read_text(encoding="utf-8"))

    def test_the_live_snapshot_has_a_valid_shape(self, live: Snapshot) -> None:
        assert checker.validate_snapshot(copy.deepcopy(live), "live") == live

    @pytest.mark.parametrize(
        ("symbol", "mutate", "path"),
        [
            ("BaseBackend", lambda d: d.update(methods=[]), "methods"),
            ("BaseBackend", lambda d: d.update(kind="widget"), "kind"),
            ("BaseBackend", lambda d: d.pop("bases"), "bases"),
            (
                "BaseBackend",
                lambda d: d["methods"]["connect"].pop("parameters"),
                "methods.connect.parameters",
            ),
            (
                "BaseBackend",
                lambda d: d["methods"]["connect"].update(kind="slot"),
                "methods.connect.kind",
            ),
            ("BaseBackend", lambda d: d.update(abstract_methods="connect"), "abstract_methods"),
            ("is_sdk_api_compatible", lambda d: d.pop("parameters"), "parameters"),
            ("is_sdk_api_compatible", lambda d: d["parameters"].append("strict"), "parameters[2]"),
            (
                "is_sdk_api_compatible",
                lambda d: d["parameters"][0].update(kind="positional"),
                "parameters[0].kind",
            ),
            (
                "is_sdk_api_compatible",
                lambda d: d["parameters"][0].pop("required"),
                "parameters[0].required",
            ),
            ("BackendCapability", lambda d: d.update(fields=[]), "fields"),
            ("BackendCapability", lambda d: d.update(frozen="yes"), "frozen"),
            ("PLUGIN_SDK_API_VERSION", lambda d: d.pop("type"), "type"),
            # Unhashable kinds must be reported, not crash a set or dict lookup.
            ("BaseBackend", lambda d: d.update(kind={}), "kind"),
            ("BaseBackend", lambda d: d.update(kind=[]), "kind"),
            (
                "BaseBackend",
                lambda d: d["methods"]["connect"].update(kind={}),
                "methods.connect.kind",
            ),
            (
                "BaseBackend",
                lambda d: d["methods"]["connect"].update(kind=[]),
                "methods.connect.kind",
            ),
            (
                "is_sdk_api_compatible",
                lambda d: d["parameters"][0].update(kind={}),
                "parameters[0].kind",
            ),
            (
                "is_sdk_api_compatible",
                lambda d: d["parameters"][0].update(kind=[]),
                "parameters[0].kind",
            ),
            ("is_sdk_api_compatible", lambda d: d.update(kind=7), "kind"),
        ],
    )
    def test_a_malformed_descriptor_fails_with_its_symbol_and_field(
        self,
        repo: Repo,
        live: Snapshot,
        monkeypatch: pytest.MonkeyPatch,
        capsys,
        symbol: str,
        mutate: Callable[[dict[str, Any]], object],
        path: str,
    ) -> None:
        malformed = copy.deepcopy(live)
        mutate(malformed["symbols"][symbol])
        repo.write_baseline(malformed)
        base = repo.commit("malformed base")
        repo.write_baseline(live)

        # A malformed candidate and a malformed base baseline both stop the check cleanly.
        assert _run_check(repo, monkeypatch, live, "--base-ref", base) == 1
        err = capsys.readouterr().err
        assert f"symbol {symbol!r} has a malformed descriptor: {path}" in err
        repo.write_baseline(malformed)
        assert _run_check(repo, monkeypatch, live) == 1
        assert f"symbol {symbol!r} has a malformed descriptor: {path}" in capsys.readouterr().err


class TestFrozenFixtureGuard:
    FIXTURE = f"{FIXTURES}/sdk_v1_0/minimal_backend/plugin.py"

    @pytest.fixture
    def base(self, repo: Repo) -> str:
        repo.write(f"{FIXTURES}/__init__.py", "")
        repo.write(self.FIXTURE, "PLUGIN = 'frozen'\n")
        return repo.commit("frozen fixtures")

    def _guard(self, repo: Repo, ref: str) -> int:
        return cast("int", guard.main(["--base-ref", ref, "--repo-root", str(repo.root)]))

    def test_unchanged_fixtures_pass(self, repo: Repo, base: str) -> None:
        assert self._guard(repo, base) == 0

    def test_a_modified_fixture_fails(self, repo: Repo, base: str, capsys) -> None:
        repo.write(self.FIXTURE, "PLUGIN = 'edited'\n")

        assert self._guard(repo, base) == 1
        err = capsys.readouterr().err
        assert f"M\t{self.FIXTURE}" in err
        assert "workflow/plugins/compatibility.mdx" in err

    def test_a_deleted_fixture_fails(self, repo: Repo, base: str, capsys) -> None:
        (repo.root / self.FIXTURE).unlink()
        repo.commit("delete a fixture")

        assert self._guard(repo, base) == 1
        assert f"D\t{self.FIXTURE}" in capsys.readouterr().err

    def test_a_fixture_replaced_by_a_symlink_fails(self, repo: Repo, base: str, capsys) -> None:
        path = repo.root / self.FIXTURE
        path.unlink()
        path.symlink_to("elsewhere.py")

        assert self._guard(repo, base) == 1
        assert f"T\t{self.FIXTURE}" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "added",
        [f"{FIXTURES}/sdk_v1_0/minimal_backend/extra.py", f"{FIXTURES}/sdk_v1_1/plugin.py"],
    )
    def test_added_fixtures_pass(self, repo: Repo, base: str, added: str, capsys) -> None:
        repo.write(added, "PLUGIN = 'new'\n")
        repo.commit("add a fixture")

        assert self._guard(repo, base) == 0
        assert "(1 added path(s))" in capsys.readouterr().out

    def test_changes_outside_the_fixtures_pass(self, repo: Repo, base: str) -> None:
        repo.write("README.md", "changed\n")

        assert self._guard(repo, base) == 0

    @pytest.mark.parametrize("ref", ["no-such-branch", "f" * 40])
    def test_an_unknown_base_ref_fails(self, repo: Repo, base: str, ref: str, capsys) -> None:
        assert base
        assert self._guard(repo, ref) == 1
        assert "is not a commit" in capsys.readouterr().err
