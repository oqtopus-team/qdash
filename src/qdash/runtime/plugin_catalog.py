"""Build and read the offline plugin catalog shipped with QDash."""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path
from typing import Self

from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field, model_validator

REGISTRY = Path(__file__).with_name("registry")


class PluginRecord(BaseModel):
    """Release metadata for one plugin. A source version is not proof of publication."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[a-z0-9]+(_[a-z0-9]+)*$")
    package: str
    version: str
    source: str
    published_version: str | None = None
    experimental: bool = False
    worker_python: str | None = Field(default=None, pattern=r"^3\.[0-9]+$")

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        """Bind each name to its local project and validate PEP 440 versions."""
        if (
            self.package != "qdash-" + self.id.replace("_", "-")
            or self.source != f"plugins/{self.package}"
        ):
            raise ValueError(f"invalid package or source for {self.id}")
        Version(self.version)
        if self.published_version is not None:
            Version(self.published_version)
        return self


class Catalog(BaseModel):
    """A self-contained snapshot with one record per plugin ID."""

    model_config = ConfigDict(extra="forbid")
    plugins: list[PluginRecord] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        """Reject ambiguous package registrations."""
        if len({item.id for item in self.plugins}) != len(self.plugins):
            raise ValueError("duplicate plugin ID")
        return self


def read_project(manifest: Path) -> PluginRecord:
    """Read static project metadata without importing the plugin."""
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    project = data.get("project", {})
    entries = project.get("entry-points", {}).get("qdash.plugins", {})
    if len(entries) != 1:
        raise ValueError(f"expected one qdash.plugins entry point in {manifest}")
    metadata = data.get("tool", {}).get("qdash", {}).get("registry", {})
    if set(metadata) - {"worker-python", "experimental", "published-version"}:
        raise ValueError(f"unknown tool.qdash.registry keys in {manifest}")
    worker = "worker" in project.get("optional-dependencies", {})
    if worker != ("worker-python" in metadata):
        raise ValueError(
            f"worker extra and tool.qdash.registry.worker-python disagree in {manifest}"
        )
    return PluginRecord.model_validate(
        {
            "id": next(iter(entries)),
            "package": project.get("name"),
            "version": project.get("version"),
            "source": f"plugins/{manifest.parent.name}",
            **{key.replace("-", "_"): value for key, value in metadata.items()},
        }
    )


def catalog(root: Path | None) -> Catalog:
    """Use checkout manifests when available, or the packaged snapshot in a wheel."""
    if root is None:
        return Catalog.model_validate_json((REGISTRY / "plugins.json").read_bytes())
    paths = sorted((root / "plugins").glob("qdash-*/pyproject.toml"))
    if not paths:
        raise ValueError(f"no plugin projects found in {root / 'plugins'}")
    return Catalog(plugins=[read_project(path) for path in paths])


def main() -> int:
    """Regenerate the bundled JSON and its schema, or check both without writing."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    snapshot = catalog(Path.cwd())
    outputs = {
        "plugins.json": snapshot.model_dump(mode="json"),
        "schema.json": Catalog.model_json_schema(),
    }
    if not args.check:
        REGISTRY.mkdir(exist_ok=True)
    for name, data in outputs.items():
        path = REGISTRY / name
        content = json.dumps(data, indent=2, sort_keys=True) + "\n"
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                sys.stderr.write(
                    f"{name} is stale. Run uv run python -m qdash.runtime.plugin_catalog\\n"
                )
                return 1
        else:
            path.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
