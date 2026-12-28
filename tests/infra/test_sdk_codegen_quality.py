"""The SDK request models keep stable, meaningful names, and the SDK codegen rules hold.

``_authoring.py`` is generated with ``PYTHON_SDK_AUTHORING_CODEGEN_OPTIONS``, which names
every inline type after its parent instead of numbering collisions. These tests run the
production authoring generation on the real and on synthetic OpenAPI documents (no Docker or
Fern needed) and pin ``scripts/codegen/validate_sdk.py``. They live under ``tests/infra``
because datamodel-code-generator is a workspace dev dependency, not one of ``qdash-sdk``.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

if TYPE_CHECKING:
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
OPENAPI = ROOT / "docs/oas/openapi.json"
AUTHORING = ROOT / "sdks/python/src/qdash/sdk/_generated/_authoring.py"

SEMANTIC_ENUMS = {
    "BringUpStepExecutionMode",
    "OneQubitStepExecutionMode",
    "TwoQubitStepExecutionMode",
    "TaskCallOnFailure",
    "DashboardCreateRequestVisibility",
    "DashboardUpdateRequestVisibility",
    "DashboardPanelModelType",
    "MetricScriptCreateRequestVisibility",
    "MetricScriptUpdateRequestVisibility",
    "MetricScriptPanelConfigView",
    "MetricScriptPanelConfigDirection",
}
SEMANTIC_ALIASES = {
    "DashboardUpdateRequestExpectedVersion",
    "MetricScriptEvaluateRequestTargets",
    "MetricScriptEvaluateRequestRevision",
    "MetricScriptUpdateRequestExpectedRevision",
    "CalibrationSpecTargetsPair",
    "TwoQubitStepRound",
    "TwoQubitStepMaxParallelOps",
    "DashboardUpdateRequestPanels",
}
DOMAIN_NAMES = [
    "T1",
    "T2",
    "CheckT1",
    "CheckT2",
    "X90",
    "X180",
    "ZX90",
    "CreateZX90",
    "CheckZX90",
    "Q1",
    "V2",
    "R2",
    "ApiV2",
    "L1Norm",
    "OAuth2Config",
]


def _load(name: str, path: Path, *, package: bool = False) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    locations = [str(path.parent)] if package else None
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=locations)
    if spec is None or spec.loader is None:
        msg = f"cannot load {path}"
        raise ImportError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# generate_python_sdk.py imports ``codegen`` as a top-level package from scripts/.
_load("codegen", SCRIPTS / "codegen/__init__.py", package=True)
validate_sdk = _load("codegen.validate_sdk", SCRIPTS / "codegen/validate_sdk.py")
generator = _load("_qdash_generate_python_sdk", SCRIPTS / "generate_python_sdk.py")


def _authoring_document() -> dict[str, Any]:
    document = generator.authoring_document(json.loads(OPENAPI.read_text(encoding="utf-8")))
    return cast("dict[str, Any]", document)


def _render(document: dict[str, Any]) -> bytes:
    return cast("bytes", generator.render_authoring_from_document(document))


def _type_names(source: bytes) -> set[str]:
    return set(validate_sdk.python_type_names(ast.parse(source)))


def _violations(source: bytes | str, path: str = "_authoring.py") -> list[str]:
    return [str(violation) for violation in validate_sdk.validate_python_source(path, source)]


def _with_schema(document: dict[str, Any], name: str, schema: dict[str, Any]) -> dict[str, Any]:
    changed = copy.deepcopy(document)
    changed["components"]["schemas"][name] = schema
    return changed


def _enum_schema(field: str, values: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "title": "Unrelated",
        "properties": {field: {"type": "string", "enum": values}},
        "required": [field],
    }


class TestAuthoringGeneration:
    def test_current_document_generates_semantic_names(self) -> None:
        rendered = _render(_authoring_document())
        names = _type_names(rendered)

        assert rendered == AUTHORING.read_bytes(), "run: ./scripts/generate.sh generate-python-sdk"
        assert _violations(rendered) == []
        assert "RootModel" not in rendered.decode()
        ast.parse(rendered, feature_version=(3, 11))
        assert names >= SEMANTIC_ENUMS | SEMANTIC_ALIASES
        assert not {name for name in names if name[-1].isdigit()}

    def test_an_unrelated_status_enum_renames_nothing(self) -> None:
        document = _authoring_document()
        before = _type_names(_render(document))
        changed = _with_schema(
            document, "ZzReportJob", _enum_schema("status", ["queued", "running", "done"])
        )

        after = _type_names(_render(changed))

        assert after - before == {"ZzReportJob", "ZzReportJobStatus"}
        assert before <= after

    def test_an_unrelated_execution_mode_enum_keeps_the_step_enums(self) -> None:
        document = _authoring_document()
        before = _type_names(_render(document))
        changed = _with_schema(
            document, "ZzBatchRun", _enum_schema("execution_mode", ["eager", "lazy"])
        )

        rendered = _render(changed)
        after = _type_names(rendered)

        assert after - before == {"ZzBatchRun", "ZzBatchRunExecutionMode"}
        assert {
            "BringUpStepExecutionMode",
            "OneQubitStepExecutionMode",
            "TwoQubitStepExecutionMode",
        } <= after
        assert _violations(rendered) == []

    def test_schema_order_does_not_change_the_output(self) -> None:
        document = _authoring_document()
        reversed_document = copy.deepcopy(document)
        schemas = reversed_document["components"]["schemas"]
        reversed_document["components"]["schemas"] = dict(reversed(list(schemas.items())))

        assert list(reversed_document["components"]["schemas"]) != list(schemas)
        assert _render(reversed_document) == _render(document)

    def test_a_new_optional_field_keeps_every_type_name(self) -> None:
        document = _authoring_document()
        before = _type_names(_render(document))
        changed = copy.deepcopy(document)
        changed["components"]["schemas"]["TaskCall"]["properties"]["note"] = {
            "type": "string",
            "enum": ["draft", "final"],
        }

        after = _type_names(_render(changed))

        assert after - before == {"TaskCallNote"}
        assert before <= after

    def test_generation_is_deterministic(self) -> None:
        document = _authoring_document()

        assert _render(document) == _render(copy.deepcopy(document))


class TestCollisionSuffixRule:
    def test_domain_identifiers_are_not_collisions(self) -> None:
        classes = "".join(f"class {name}(BaseModel):\n    pass\n\n\n" for name in DOMAIN_NAMES)
        typescript = "".join(f"export interface {name} {{}}\n" for name in DOMAIN_NAMES)

        assert _violations(f"from pydantic import BaseModel\n\n\n{classes}") == []
        assert validate_sdk.validate_typescript_source("api/types.ts", typescript) == []
        assert (
            validate_sdk.validate_exports("calibration_spec.py", f"__all__ = {DOMAIN_NAMES!r}")
            == []
        )

    @pytest.mark.parametrize(
        ("source", "symbol"),
        [
            ("class ExecutionMode1(StrEnum):\n    a = 'a'\n", "ExecutionMode1"),
            ("class StepId2(BaseModel):\n    pass\n", "StepId2"),
            ("CallId2 = TypeAliasType('CallId2', str)\n", "CallId2"),
            ("Status1: TypeAlias = str\n", "Status1"),
            ("class API(BaseModel):\n    pass\n\n\nclass API1(BaseModel):\n    pass\n", "API1"),
            ("class StepId(RootModel[str]):\n    root: str\n", "StepId"),
        ],
    )
    def test_collision_names_and_root_models_are_caught(self, source: str, symbol: str) -> None:
        found = validate_sdk.validate_python_source("_authoring.py", source)

        assert [violation.symbol for violation in found] == [symbol]

    def test_a_root_model_outside_the_authoring_module_is_not_flagged(self) -> None:
        assert _violations("class Wrapper(RootModel[str]):\n    root: str\n", "types/x.py") == []

    @pytest.mark.parametrize(
        ("source", "symbol"),
        [
            ("export interface Visibility1 {}\n", "Visibility1"),
            ("export type ID = string;\nexport type ID1 = number;\n", "ID1"),
            ("export const Name1 = {} as const;\n", "Name1"),
            ("export enum Source1 { A = 'a' }\n", "Source1"),
        ],
    )
    def test_typescript_collision_names_are_caught(self, source: str, symbol: str) -> None:
        found = validate_sdk.validate_typescript_source("api/types.ts", source)

        assert [violation.symbol for violation in found] == [symbol]

    def test_private_and_numbered_exports_are_caught(self) -> None:
        found = validate_sdk.validate_exports(
            "calibration_spec.py", "__all__ = ['Pipeline', '_helper', '__version__', 'StepId1']\n"
        )

        assert sorted((v.symbol, v.rule) for v in found) == [
            ("StepId1", "collision-suffix"),
            ("_helper", "private-export"),
        ]


class TestLegacyClientIsolation:
    @pytest.mark.parametrize(
        "source",
        [
            "from generate_python_client_models import CODEGEN_OPTIONS\n",
            "import generate_python_client_models\n",
            "from qdash.client import Client\n",
            "import qdash.client.services.models\n",
            "importlib.import_module('qdash.client')\n",
            "spec_from_file_location('m', 'clients/python/src/qdash/client/__init__.py')\n",
        ],
    )
    def test_python_legacy_imports_are_caught(self, source: str) -> None:
        assert validate_sdk.validate_python_isolation("scripts/x.py", source) != []

    @pytest.mark.parametrize(
        "source",
        [
            "import { Client } from '@oqtopus-team/qdash-client';\n",
            'export * from "@oqtopus-team/qdash-client/models";\n',
            "const client = await import('@oqtopus-team/qdash-client');\n",
            "const c = require('../../clients/typescript/src/index');\n",
            "import '@oqtopus-team/qdash-client';\n",
        ],
    )
    def test_typescript_legacy_imports_are_caught(self, source: str) -> None:
        assert validate_sdk.validate_typescript_isolation("src/x.ts", source) != []

    def test_prose_and_unrelated_imports_pass(self) -> None:
        typescript = (
            "/** Does not depend on `@oqtopus-team/qdash-client`. */\nimport { z } from 'zod';\n"
        )
        python = "from qdash.sdk import Client\nimport qdash.clienteles\n"

        assert validate_sdk.validate_typescript_isolation("src/x.ts", typescript) == []
        assert validate_sdk.validate_python_isolation("sdks/python/src/x.py", python) == []


def test_the_repository_passes_every_codegen_rule() -> None:
    violations = validate_sdk.validate_repo(ROOT)

    assert [str(violation) for violation in violations] == []
    assert frozenset() == validate_sdk.ALLOWED_NUMERIC_TYPE_NAMES
