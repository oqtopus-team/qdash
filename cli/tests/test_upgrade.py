from __future__ import annotations

import json
import shlex

import pytest

from qdash_cli.domain.env import parse_env, update_env_text
from qdash_cli.domain.versions import compare_versions, normalize_release_tag
from qdash_cli.infra.github import RELEASE_COMPOSE_URL_TEMPLATE, compose_ref_for_version
from qdash_cli.infra.runner import CommandResult
from qdash_cli.infra.templates import compose_template

# A release's compose.yaml that differs from the bundled template.
RELEASE_COMPOSE = compose_template() + "# from the release\n"


def _env(installed):
    return parse_env((installed / ".env").read_text())


def _set_version(installed, version):
    env_path = installed / ".env"
    env_path.write_text(update_env_text(env_path.read_text(), {"QDASH_VERSION": version}))


def _serve_compose(web, ref, text=RELEASE_COMPOSE):
    web.texts[RELEASE_COMPOSE_URL_TEMPLATE.format(ref=ref)] = text


def test_upgrade_dry_run_changes_nothing(harness, installed):
    before = (installed / ".env").read_text()
    assert harness("upgrade", "--to", "1.2.3", "--dry-run", str(installed)) == 0
    assert (installed / ".env").read_text() == before
    assert harness.runner.calls == []
    assert not (installed / "backups").exists()
    assert "QDASH_VERSION: latest -> 1.2.3" in harness.out
    assert "MONGO_VERSION: 9.0.8 (unchanged" in harness.out
    assert "-QDASH_VERSION=latest +QDASH_VERSION=1.2.3" in harness.out
    assert "docker compose -p site pull" in harness.out


def test_upgrade_backs_up_updates_and_restarts(harness, installed):
    before = (installed / ".env").read_text()
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 0
    after = (installed / ".env").read_text()
    assert _env(installed)["QDASH_VERSION"] == "1.2.3"
    assert _env(installed)["MONGO_VERSION"] == "9.0.8"
    assert update_env_text(before, {"QDASH_VERSION": "1.2.3"}) == after
    backups = list((installed / "backups").iterdir())
    assert len(backups) == 1
    assert parse_env((backups[0] / ".env").read_text())["QDASH_VERSION"] == "latest"
    kinds = [(call.kind, call.argv[2]) for call in harness.runner.calls]
    assert kinds == [
        ("run", "ps"),
        ("to_file", "exec"),
        ("interactive", "pull"),
        ("interactive", "up"),
        ("run", "port"),
    ]
    assert "Upgraded QDash from latest to 1.2.3." in harness.out


def test_upgrade_skip_backup(harness, installed):
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    assert not (installed / "backups").exists()
    assert [c.argv[2] for c in harness.runner.calls] == ["pull", "up"]


def test_upgrade_pull_failure_restores_env(harness, installed):
    before = (installed / ".env").read_text()
    harness.runner.results[("docker", "compose", "pull")] = CommandResult(1)
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", str(installed)) == 1
    assert (installed / ".env").read_text() == before
    assert "restored to latest" in harness.err
    assert [c.argv[2] for c in harness.runner.calls] == ["pull"]


def test_upgrade_health_failure_prints_rollback(harness, installed):
    clock = iter(range(0, 1000, 10))
    harness.runtime.monotonic = lambda: float(next(clock))
    harness.runtime.http_ok = lambda _url: False
    assert harness("upgrade", "--to", "1.2.3", "--timeout", "15", str(installed)) == 1
    assert "To roll back:" in harness.err
    assert "QDASH_VERSION=latest" in harness.err
    assert "mongorestore" in harness.err
    assert "mongo.archive.gz" in harness.err
    assert _env(installed)["MONGO_VERSION"] == "9.0.8"


def test_upgrade_aborts_when_backup_fails(harness, installed):
    before = (installed / ".env").read_text()
    harness.runner.results[("docker", "compose", "exec")] = CommandResult(1, stderr="mongo is down")
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 1
    assert (installed / ".env").read_text() == before
    assert [c.kind for c in harness.runner.calls] == ["run", "to_file"]


def test_upgrade_requires_mongo_version(harness, installed):
    env = installed / ".env"
    env.write_text(update_env_text(env.read_text(), {"MONGO_VERSION": ""}))
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 1
    assert "MONGO_VERSION is not set" in harness.err


def test_upgrade_validates_tag(harness, installed):
    assert harness("upgrade", "--to", "1.2.3; rm -rf /", str(installed)) == 1
    assert "invalid image tag" in harness.err


def test_upgrade_without_to_offline_asks_for_to(harness, installed):
    before = (installed / ".env").read_text()
    assert harness("upgrade", str(installed)) == 1
    assert "pass the version explicitly with --to <VERSION>" in harness.err
    assert (installed / ".env").read_text() == before
    assert harness.runner.calls == []


def test_upgrade_interrupted_pull_restores_env(harness, installed, monkeypatch):
    before = (installed / ".env").read_text()

    def interrupt(argv, *, cwd=None):
        assert _env(installed)["QDASH_VERSION"] == "1.2.3"
        raise KeyboardInterrupt

    monkeypatch.setattr(harness.runner, "run_interactive", interrupt)
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", str(installed)) == 130
    assert (installed / ".env").read_text() == before
    assert "QDASH_VERSION restored to latest" in harness.err


@pytest.mark.parametrize("skip_backup", [False, True])
def test_upgrade_rollback_help_quotes_paths(harness, tmp_path, skip_backup):
    site = tmp_path / "my qdash"
    assert harness("init", "--local", str(site)) == 0
    harness.runtime.http_ok = lambda _url: False
    clock = iter(range(0, 1000, 10))
    harness.runtime.monotonic = lambda: float(next(clock))
    extra = ["--skip-backup"] if skip_backup else []
    assert harness("upgrade", "--to", "1.2.3", "--timeout", "15", *extra, str(site)) == 1
    assert f"qdash up {shlex.quote(str(site))}" in harness.err
    if not skip_backup:
        [backup] = (site / "backups").iterdir()
        assert f"(cd {shlex.quote(str(site))} && " in harness.err
        assert f"< {shlex.quote(str(backup / 'mongo.archive.gz'))}\n" in harness.err


def test_upgrade_dry_run_reports_a_compose_refresh(harness, installed):
    (installed / "compose.yaml").write_text("services: {}\n")
    assert harness("upgrade", "--to", "1.2.3", "--dry-run", str(installed)) == 0
    assert (installed / "compose.yaml").read_text() == "services: {}\n"
    assert "compose.yaml: replace with QDash 1.2.3's compose.yaml from GitHub" in harness.out
    assert "compose.override.yaml" in harness.out


def test_upgrade_dry_run_json_marks_the_compose_refresh(harness, installed):
    (installed / "compose.yaml").write_text("services: {}\n")
    assert harness("upgrade", "--to", "1.2.3", "--dry-run", "--json", str(installed)) == 0
    assert json.loads(harness.out)["plan"]["compose_updated"] is True


def test_upgrade_leaves_a_current_compose_alone(harness, installed):
    before = (installed / "compose.yaml").read_text()
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    assert (installed / "compose.yaml").read_text() == before
    assert "compose.yaml" not in harness.out


def test_upgrade_refreshes_compose_and_creates_the_override_dir(harness, installed):
    (installed / "compose.yaml").write_text("services: {}\n")
    (installed / "config").rmdir()
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 0
    assert (installed / "compose.yaml").read_text() == compose_template()
    assert (installed / "config").is_dir()
    backups = list((installed / "backups").iterdir())
    assert (backups[0] / "compose.yaml").read_text() == "services: {}\n"
    assert "keep local changes in compose.override.yaml" in harness.out


def test_upgrade_creates_a_custom_override_dir(harness, installed, tmp_path):
    custom = tmp_path / "site-config"
    path = installed / ".env"
    path.write_text(update_env_text(path.read_text(), {"QDASH_CONFIG_OVERRIDE_PATH": str(custom)}))
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    assert custom.is_dir()


def test_upgrade_pull_failure_restores_compose_too(harness, installed):
    (installed / "compose.yaml").write_text("services: {}\n")
    harness.runner.results[("docker", "compose", "pull")] = CommandResult(1)
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", str(installed)) == 1
    assert (installed / "compose.yaml").read_text() == "services: {}\n"
    assert "QDASH_VERSION and compose.yaml restored to latest" in harness.err


def test_upgrade_interrupted_pull_restores_compose(harness, installed):
    (installed / "compose.yaml").write_text("services: {}\n")
    before = (installed / ".env").read_text()

    def interrupt(argv, *, cwd=None):
        raise KeyboardInterrupt

    harness.runner.run_interactive = interrupt
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", str(installed)) == 130
    assert (installed / "compose.yaml").read_text() == "services: {}\n"
    assert (installed / ".env").read_text() == before


def test_upgrade_health_failure_rollback_restores_compose(harness, installed):
    (installed / "compose.yaml").write_text("services: {}\n")
    clock = iter(range(0, 1000, 10))
    harness.runtime.monotonic = lambda: float(next(clock))
    harness.runtime.http_ok = lambda _url: False
    assert harness("upgrade", "--to", "1.2.3", "--timeout", "15", str(installed)) == 1
    assert "Restore compose.yaml from" in harness.err


def test_upgrade_refuses_an_override_path_that_is_a_file(harness, installed):
    (installed / "compose.yaml").write_text("services: {}\n")
    (installed / "config").rmdir()
    (installed / "config").write_text("not a directory\n")
    before_env = (installed / ".env").read_text()

    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", str(installed)) == 1

    assert "is not a directory" in harness.err
    assert (installed / ".env").read_text() == before_env
    assert (installed / "compose.yaml").read_text() == "services: {}\n"
    assert harness.runner.calls == []


def test_upgrade_leaves_files_alone_when_the_override_dir_cannot_be_created(harness, installed):
    (installed / "compose.yaml").write_text("services: {}\n")
    (installed / "blocker").write_text("a file\n")
    path = installed / ".env"
    path.write_text(
        update_env_text(path.read_text(), {"QDASH_CONFIG_OVERRIDE_PATH": "./blocker/sub"})
    )
    before_env = path.read_text()

    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 1

    assert "cannot create the configuration override directory" in harness.err
    assert path.read_text() == before_env
    assert (installed / "compose.yaml").read_text() == "services: {}\n"
    # It fails before the backup stops any service.
    assert harness.runner.calls == []
    assert not (installed / "backups").exists()


def test_upgrade_creates_the_override_dir_a_shell_export_names(harness, installed, tmp_path):
    exported = tmp_path / "exported-config"
    harness.runtime.environ = {"QDASH_CONFIG_OVERRIDE_PATH": str(exported)}
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    # Compose mounts the exported directory, not the one .env names.
    assert exported.is_dir()


def test_upgrade_checks_the_override_dir_a_shell_export_names(harness, installed, tmp_path):
    exported = tmp_path / "exported-config"
    exported.write_text("not a directory\n")
    harness.runtime.environ = {"QDASH_CONFIG_OVERRIDE_PATH": str(exported)}
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", str(installed)) == 1
    assert f"{exported} is not a directory" in harness.err
    assert harness.runner.calls == []


def test_upgrade_restores_compose_when_restoring_env_fails(harness, installed, monkeypatch):
    (installed / "compose.yaml").write_text("services: {}\n")
    env_path = installed / ".env"
    real_write_text = type(env_path).write_text
    writes = {"env": 0}

    def write_text(self, *args, **kwargs):
        if self == env_path:
            writes["env"] += 1
            if writes["env"] > 1:
                raise PermissionError(13, "Permission denied")
        return real_write_text(self, *args, **kwargs)

    def interrupt(argv, *, cwd=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(type(env_path), "write_text", write_text)
    harness.runner.run_interactive = interrupt
    # The interruption still surfaces; the failed .env restore does not replace it.
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", str(installed)) == 130
    assert (installed / "compose.yaml").read_text() == "services: {}\n"
    assert "compose.yaml restored to latest" in harness.err
    assert f"cannot restore {env_path}: Permission denied" in harness.err


@pytest.mark.parametrize(
    ("version", "ref"),
    [("1.2.3", "v1.2.3"), ("beta", "develop"), ("latest", "main"), ("1.2", None), ("dev", None)],
)
def test_compose_ref_for_version(version, ref):
    assert compose_ref_for_version(version) == ref


@pytest.mark.parametrize(
    ("left", "right", "order"),
    [
        ("1.2.3", "1.4.0", -1),
        ("1.4.0", "1.4.0", 0),
        ("1.10.0", "1.9.9", 1),
        ("1.2.3", "latest", None),
    ],
)
def test_compare_versions(left, right, order):
    assert compare_versions(left, right) == order


def test_upgrade_uses_the_target_releases_compose(harness, installed, web):
    _serve_compose(web, "v1.2.3")
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    assert (installed / "compose.yaml").read_text() == RELEASE_COMPOSE
    assert "QDash 1.2.3's compose.yaml from GitHub" in harness.out
    assert "warning:" not in harness.err


def test_upgrade_json_names_the_compose_source_without_its_text(harness, installed, web):
    _serve_compose(web, "v1.2.3")
    assert harness("upgrade", "--to", "1.2.3", "--dry-run", "--json", str(installed)) == 0
    plan = json.loads(harness.out)["plan"]
    assert plan["compose_source"] == "release"
    assert plan["compose_updated"] is True
    assert plan["warnings"] == []
    assert "compose_text" not in plan
    assert "from the release" not in harness.out


@pytest.mark.parametrize("target", ["1.2.3", "latest", "beta"])
def test_upgrade_to_another_version_stops_without_its_compose(harness, installed, web, target):
    web.texts.clear()
    _set_version(installed, "1.0.0")
    before = {name: (installed / name).read_text() for name in (".env", "compose.yaml")}
    assert harness("upgrade", "--to", target, str(installed)) == 1
    assert f"cannot fetch compose.yaml for QDash {target} from GitHub" in harness.err
    assert "--use-bundled-compose" in harness.err
    assert {name: (installed / name).read_text() for name in before} == before
    assert harness.runner.calls == []


def test_upgrade_use_bundled_compose_continues_with_a_warning(harness, installed, web):
    web.texts.clear()
    (installed / "compose.yaml").write_text("services: {}\n")
    argv = ["upgrade", "--to", "1.2.3", "--use-bundled-compose", "--skip-backup", "--no-wait"]
    assert harness(*argv, str(installed)) == 0
    assert (installed / "compose.yaml").read_text() == compose_template()
    assert "cannot fetch compose.yaml for QDash 1.2.3 from GitHub" in harness.err
    assert "bundled template" in harness.out
    assert _env(installed)["QDASH_VERSION"] == "1.2.3"


def test_upgrade_json_reports_the_bundled_compose_warning(harness, installed, web):
    web.texts.clear()
    argv = ["upgrade", "--to", "1.2.3", "--use-bundled-compose", "--dry-run", "--json"]
    assert harness(*argv, str(installed)) == 0
    plan = json.loads(harness.out)["plan"]
    assert plan["compose_source"] == "bundled"
    assert len(plan["warnings"]) == 1
    assert "--use-bundled-compose" in plan["warnings"][0]


@pytest.mark.parametrize(
    "text",
    [
        "services: [unclosed\n",
        "- just\n- a list\n",
        "services:\n  api: {}\n",
        "services: none\n",
    ],
)
def test_upgrade_rejects_a_fetched_compose_that_is_not_qdashs(harness, installed, web, text):
    _serve_compose(web, "v1.2.3", text)
    (installed / "compose.yaml").write_text("services: {}\n")
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 1
    assert (installed / "compose.yaml").read_text() == "services: {}\n"
    assert "cannot fetch compose.yaml for QDash 1.2.3" in harness.err


def test_upgrade_fetches_the_branch_compose_for_a_moving_tag(harness, installed, web):
    _serve_compose(web, "develop")
    assert harness("upgrade", "--to", "beta", "--skip-backup", "--no-wait", str(installed)) == 0
    assert (installed / "compose.yaml").read_text() == RELEASE_COMPOSE
    assert RELEASE_COMPOSE_URL_TEMPLATE.format(ref="develop") in web.requests


def test_upgrade_to_the_running_release_does_nothing(harness, installed):
    _set_version(installed, "1.2.3")
    before = (installed / ".env").read_text()
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 0
    assert harness.runner.calls == []
    assert not (installed / "backups").exists()
    assert (installed / ".env").read_text() == before
    assert "already at 1.2.3" in harness.out
    assert "Upgraded" not in harness.out


def test_upgrade_json_marks_already_up_to_date(harness, installed, web):
    _set_version(installed, "1.2.3")
    _serve_compose(web, "v1.2.3", compose_template())
    assert harness("upgrade", "--to", "1.2.3", "--json", str(installed)) == 0
    result = json.loads(harness.out)
    assert result["already_up_to_date"] is True
    assert result["plan"]["already_up_to_date"] is True
    assert result["plan"]["backup"] is None
    assert harness.runner.calls == []


def test_upgrade_to_the_running_release_still_refreshes_a_changed_compose(harness, installed, web):
    _set_version(installed, "1.2.3")
    _serve_compose(web, "v1.2.3")
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    assert (installed / "compose.yaml").read_text() == RELEASE_COMPOSE
    assert [c.argv[2] for c in harness.runner.calls] == ["pull", "up"]


def test_upgrade_does_not_ask_when_the_latest_release_is_running(harness, installed, web):
    web.documents["https://api.github.com/repos/oqtopus-team/qdash/releases/latest"] = {
        "tag_name": "v1.2.3"
    }
    _set_version(installed, "1.2.3")
    harness.is_tty = True
    assert harness("upgrade", str(installed)) == 0
    assert "?" not in harness.err
    assert "already at 1.2.3" in harness.out


def test_upgrade_blocks_a_downgrade(harness, installed):
    _set_version(installed, "1.4.0")
    before = (installed / ".env").read_text()
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 1
    assert "downgrading QDash from 1.4.0 to 1.2.3 is blocked" in harness.err
    assert "--allow-downgrade" in harness.err
    assert (installed / ".env").read_text() == before
    assert harness.runner.calls == []


def test_upgrade_allow_downgrade_proceeds(harness, installed):
    _set_version(installed, "1.4.0")
    argv = ["upgrade", "--to", "1.2.3", "--allow-downgrade", "--skip-backup", "--no-wait"]
    assert harness(*argv, str(installed)) == 0
    assert _env(installed)["QDASH_VERSION"] == "1.2.3"
    assert "Upgraded QDash from 1.4.0 to 1.2.3." in harness.out


def test_upgrade_from_a_moving_tag_is_never_a_downgrade(harness, installed):
    _set_version(installed, "beta")
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    assert _env(installed)["QDASH_VERSION"] == "1.2.3"


def test_upgrade_to_the_running_release_offline_keeps_the_installed_compose(
    harness, installed, web
):
    web.texts.clear()
    _set_version(installed, "1.2.3")
    custom = compose_template() + "# tuned for this site\n"
    (installed / "compose.yaml").write_text(custom)
    assert harness("upgrade", "--to", "1.2.3", "--json", str(installed)) == 0
    result = json.loads(harness.out)
    assert result["already_up_to_date"] is True
    assert result["plan"]["compose_updated"] is False
    assert result["plan"]["compose_source"] == "installed"
    assert "keeping the installed compose.yaml" in result["plan"]["warnings"][0]
    assert result["plan"]["backup"] is None
    assert (installed / "compose.yaml").read_text() == custom
    assert harness.runner.calls == []
    assert not (installed / "backups").exists()


@pytest.mark.parametrize(
    ("text", "normalized"),
    [
        ("v1.12.0", "1.12.0"),
        ("V1.12.0", "1.12.0"),
        ("v2.0.0-beta.1", "2.0.0-beta.1"),
        ("1.12.0", "1.12.0"),
        ("latest", "latest"),
        ("beta", "beta"),
        ("vnotaversion", "vnotaversion"),
        ("sha-abc1234", "sha-abc1234"),
        ("v", "v"),
    ],
)
def test_normalize_release_tag(text, normalized):
    assert normalize_release_tag(text) == normalized


def test_upgrade_drops_a_leading_v_from_the_target(harness, installed, web):
    web.requests.clear()
    assert harness("upgrade", "--to", "v1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    assert _env(installed)["QDASH_VERSION"] == "1.2.3"
    assert RELEASE_COMPOSE_URL_TEMPLATE.format(ref="v1.2.3") in web.requests
    assert "Upgraded QDash from latest to 1.2.3." in harness.out


def test_upgrade_leading_v_target_compares_with_the_running_release(harness, installed):
    _set_version(installed, "1.2.3")
    assert harness("upgrade", "--to", "v1.2.3", str(installed)) == 0
    assert "already at 1.2.3" in harness.out
    assert harness.runner.calls == []


def test_upgrade_already_up_to_date_suggests_up_or_force(harness, installed):
    _set_version(installed, "1.2.3")
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 0
    assert f"qdash up {installed}" in harness.out
    assert f"qdash upgrade --to 1.2.3 --force {installed}" in harness.out


def test_upgrade_force_reapplies_the_running_release(harness, installed):
    _set_version(installed, "1.2.3")
    assert harness("upgrade", "--to", "1.2.3", "--force", "--no-wait", str(installed)) == 0
    assert [c.argv[2] for c in harness.runner.calls] == ["ps", "exec", "pull", "up"]
    assert len(list((installed / "backups").iterdir())) == 1
    assert "Upgraded QDash from 1.2.3 to 1.2.3." in harness.out


def test_upgrade_force_offline_keeps_the_installed_compose(harness, installed, web):
    web.texts.clear()
    _set_version(installed, "1.2.3")
    custom = compose_template() + "# tuned for this site\n"
    (installed / "compose.yaml").write_text(custom)
    argv = ["upgrade", "--to", "1.2.3", "--force", "--skip-backup", "--no-wait"]
    assert harness(*argv, str(installed)) == 0
    assert (installed / "compose.yaml").read_text() == custom
    assert [c.argv[2] for c in harness.runner.calls] == ["pull", "up"]


def test_upgrade_refuses_a_source_checkout(harness, installed):
    (installed / "src" / "qdash").mkdir(parents=True)
    (installed / "deploy").mkdir()
    (installed / "deploy" / "compose.yaml").write_text(compose_template())
    before = (installed / ".env").read_text()
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 1
    assert "is a QDash source checkout" in harness.err
    assert "task deploy" in harness.err
    assert "qdash init --from" in harness.err
    assert (installed / ".env").read_text() == before
    assert harness.runner.calls == []


def test_upgrade_accepts_an_installation_with_only_a_deploy_directory(harness, installed):
    (installed / "deploy").mkdir()
    (installed / "deploy" / "compose.yaml").write_text(compose_template())
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
