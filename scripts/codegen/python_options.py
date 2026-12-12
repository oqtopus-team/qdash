"""datamodel-code-generator options for the repository's generated Pydantic models.

Two outputs share one option base but are generated independently:

* the legacy qdash-client models (``clients/python/src/qdash/client/services/models.py``),
  whose options must not change so that file stays byte-for-byte identical; and
* the strict request models of ``qdash.sdk`` (``sdks/python/src/qdash/sdk/_generated/
  _authoring.py``), which name every inline type after its parent instead of numbering
  collisions, and keep constrained values as plain annotated types instead of root models.
"""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

SHARED_DATAMODEL_CODEGEN_OPTIONS: tuple[str, ...] = (
    "--use-schema-description",
    "--field-constraints",
    "--use-annotated",
    "--use-field-description",
    "--input-file-type",
    "openapi",
    "--collapse-root-models",
    "--enum-field-as-literal",
    "one",
    "--set-default-enum-member",
    "--use-union-operator",
    "--use-subclass-enum",
    "--output-model-type",
    "pydantic_v2.BaseModel",
    "--disable-timestamp",
    "--use-standard-collections",
    "--strict-nullable",
    "--use-default",
    # Pin the formatters datamodel-codegen applies so the output stays stable when its
    # default changes.
    "--formatters",
    "black",
    "isort",
)

LEGACY_CLIENT_CODEGEN_OPTIONS: tuple[str, ...] = (
    *SHARED_DATAMODEL_CODEGEN_OPTIONS,
    "--target-python-version",
    "3.12",
)

# qdash-sdk supports Python 3.11, so the target stays 3.11: with --use-type-alias it emits
# typing_extensions.TypeAliasType, which runs on 3.11 and 3.12, where 3.12 would emit PEP 695
# ``type X = ...`` statements that 3.11 cannot parse.
PYTHON_SDK_AUTHORING_CODEGEN_OPTIONS: tuple[str, ...] = (
    *SHARED_DATAMODEL_CODEGEN_OPTIONS,
    "--target-python-version",
    "3.11",
    "--naming-strategy",
    "parent-prefixed",
    "--collapse-constrained-root-models-as-annotated",
    "--use-type-alias",
)


def run_datamodel_codegen(
    openapi_path: Path,
    output_path: Path,
    *,
    options: Sequence[str],
    cwd: Path | None = None,
) -> None:
    """Generate ``output_path`` from the OpenAPI document ``openapi_path`` with ``options``.

    Raises:
        subprocess.CalledProcessError: datamodel-code-generator failed.
    """
    subprocess.run(
        [
            sys.executable,
            # The pinned release warns about future default changes the options pin.
            "-W",
            "ignore::FutureWarning",
            "-m",
            "datamodel_code_generator",
            *options,
            "--input",
            str(openapi_path),
            "--output",
            str(output_path),
        ],
        cwd=cwd,
        check=True,
    )
