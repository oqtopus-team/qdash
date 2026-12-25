"""Check that the API and the Pi Agent Runtime layer the configuration the same way.

Both read ``tests/fixtures/config_parity/cases.json``: this module through
:class:`qdash.common.config.loader.ConfigLoader`, and ``agent-runtime/test/config-parity.test.mjs``
through ``config-layers.ts``, ``agent-profile.ts``, and ``config.ts``. A case may name the
result the runtime gives instead (``runtime_expected``) where the two differ on purpose; this
module checks that every such case also says why.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.config.loader import ConfigLoader

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "config_parity"
CASES: dict[str, Any] = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))

SELECTION_ENVS = (
    "QDASH_CONFIG_DIR",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "AGENT_CONFIG_PATH",
    "COPILOT_CONFIG_PATH",
    "QDASH_AGENT_PROFILE",
    "QDASH_COPILOT_PROFILE",
    "CHAT_CONFIG_PATH",
    "EVALUATION_CONFIG_PATH",
    "QDASH_PARITY_HOST",
    "QDASH_PARITY_UNSET",
)
"""Every variable a case reads; each case starts with all of them unset."""


@pytest.fixture(autouse=True)
def _isolated_loader(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in SELECTION_ENVS:
        monkeypatch.delenv(name, raising=False)
    ConfigLoader.clear_cache()
    yield
    ConfigLoader.clear_cache()


def _ids(cases: list[dict[str, Any]]) -> list[str]:
    return [str(case["name"]) for case in cases]


def _set_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value.replace("{fixtures}", str(FIXTURES)))


@pytest.mark.parametrize("case", CASES["documents"], ids=_ids(CASES["documents"]))
def test_override_documents_merge_as_the_runtime_does(
    case: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = FIXTURES / "documents" / case["name"]
    base, override = tmp_path / "config", tmp_path / "config.d"
    for layer, name in ((base, "base.yaml"), (override, "override.yaml")):
        (layer / "app").mkdir(parents=True)
        if (source / name).is_file():
            shutil.copyfile(source / name, layer / "app" / "settings.yaml")
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(base))
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(override))
    _set_env(monkeypatch, case["env"])

    assert ConfigLoader.load_settings() == case["expected"]


@pytest.mark.parametrize("case", CASES["agent"], ids=_ids(CASES["agent"]))
def test_agent_layers_resolve_as_the_runtime_does(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(FIXTURES / case["base"]))
    if case["override"] is not None:
        monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(FIXTURES / case["override"]))
    _set_env(monkeypatch, case["env"])

    assert ConfigLoader.load_agent() == case["expected"]


def test_every_divergence_is_explained() -> None:
    cases = [*CASES["documents"], *CASES["agent"]]
    for case in cases:
        assert ("runtime_expected" in case) == bool(case.get("divergence")), case["name"]
    assert len({case["name"] for case in cases}) == len(cases)


def test_every_fixture_file_belongs_to_a_case() -> None:
    documents = {path.name for path in (FIXTURES / "documents").iterdir()}
    assert documents == {case["name"] for case in CASES["documents"]}
