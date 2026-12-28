#!/usr/bin/env python3
"""Generate the standalone Docker Compose files in deploy/ and the release bundle of them.

The repository-root ``compose.yaml`` is the one topology of published images, and each published
backend overlay is written in its plugin directory, ``plugins/qdash-<name>/deploy/compose.yaml``.
A host without a checkout runs copies of both:

- ``--sync-deploy`` writes ``deploy/compose.yaml`` and ``deploy/compose.<name>.yaml``, which
  operators download one by one; ``--check`` fails when a committed copy is out of date.
- ``--archive PATH`` packs the same files with ``.env.example`` and ``README.md`` as the
  ``.tar.gz`` a release attaches. ``--version`` pins ``QDASH_VERSION`` to the image tag that
  publish-images.yml publishes for the release. The same inputs give the same bytes.

Overlays that build their images from a checkout (LabOne Q, Qblox) and
``deploy/compose.build.yaml`` are left out. Stdlib only, because the release workflow runs it
without the project environment.
"""

from __future__ import annotations

import argparse
import gzip
import io
import re
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANONICAL_COMPOSE = "compose.yaml"
ENV_EXAMPLE = "deploy/.env.example"
README = "deploy/README.md"
# The backend overlays whose images publish-images.yml publishes.
PUBLISHED_OVERLAYS = ("qm", "qibocal-emulator", "tergite-emulator")
# The archive's one top-level directory. It has no version, so a newer bundle unpacks over it.
BUNDLE_DIR = "qdash-deploy"
SYNC_COMMAND = "./scripts/generate.sh generate-deploy-bundle"

STANDALONE_HEADER = """\
# QDash from prebuilt images. Copy .env.example to .env, edit it, and run `docker compose up -d`;
# see README.md. It needs no repository checkout and builds nothing.
# Generated from the repository-root compose.yaml by scripts/generate_deploy_bundle.py; do not
# edit it. Keep local changes in compose.override.yaml, which an update does not replace.
"""
# What a standalone directory changes in the root compose.yaml, below its header comment. Each
# text must occur exactly once, so an edit of the root file cannot silently drop a change.
STANDALONE_REPLACEMENTS = (
    ("name: ${ENV:-default}\n", "name: ${ENV:-qdash}\n"),
    ("      ENV: ${ENV:-dev}\n", "      ENV: ${ENV:-qdash}\n"),
    ("      - ENV=${ENV:-dev}\n", "      - ENV=${ENV:-qdash}\n"),
    (
        "see docs/src/content/docs/user-guide/mongodb-upgrade.mdx}",
        "see https://oqtopus-team.github.io/qdash/user-guide/mongodb-upgrade/}",
    ),
)

UNPINNED_VERSION = "QDASH_VERSION=latest\n"
# The versions image-release.mjs tags images with: a release X.Y.Z or a beta X.Y.Z-beta.N.
RELEASE_VERSION = re.compile(
    r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-beta\.[1-9]\d*)?", re.ASCII
)
# client-release.mjs reads 0.0.0 as "no release yet" and never publishes it.
NO_RELEASE = "0.0.0"
# Docker's limit. A release is also tagged vX.Y.Z, so the limit includes the "v".
MAX_IMAGE_TAG_LENGTH = 128


class BundleError(Exception):
    """A source file or an argument the bundle cannot be generated from."""


def _read(root: Path, name: str) -> str:
    try:
        return (root / name).read_bytes().decode("utf-8")
    except FileNotFoundError as error:
        message = f"{name} does not exist"
        raise BundleError(message) from error


def _replace_once(text: str, old: str, new: str, source: str) -> str:
    count = text.count(old)
    if count != 1:
        message = (
            f"{source} must contain {old.strip()!r} exactly once, found {count}; "
            "update scripts/generate_deploy_bundle.py with it"
        )
        raise BundleError(message)
    return text.replace(old, new)


def standalone_compose(canonical: str) -> str:
    """The root compose.yaml as a file that runs alone in a directory."""
    lines = canonical.splitlines(keepends=True)
    body_start = next((i for i, line in enumerate(lines) if not line.startswith("#")), len(lines))
    body = "".join(lines[body_start:])
    for old, new in STANDALONE_REPLACEMENTS:
        body = _replace_once(body, old, new, CANONICAL_COMPOSE)
    return STANDALONE_HEADER + body


def compose_files(root: Path) -> dict[str, str]:
    """The generated Compose files by their name in deploy/ and in the bundle."""
    files = {"compose.yaml": standalone_compose(_read(root, CANONICAL_COMPOSE))}
    for name in PUBLISHED_OVERLAYS:
        files[f"compose.{name}.yaml"] = _read(root, f"plugins/qdash-{name}/deploy/compose.yaml")
    return files


def drifted_files(root: Path) -> list[str]:
    """The paths under deploy/ that are missing or differ from the generated content."""
    drifted = []
    for name, content in compose_files(root).items():
        path = root / "deploy" / name
        if not path.is_file() or path.read_bytes() != content.encode("utf-8"):
            drifted.append(f"deploy/{name}")
    return drifted


def sync_deploy(root: Path) -> list[str]:
    """Write the generated files that are out of date and return their paths."""
    files = compose_files(root)
    drifted = drifted_files(root)
    for path in drifted:
        (root / path).write_bytes(files[Path(path).name].encode("utf-8"))
    return drifted


def image_version(version: str) -> str:
    """The image tag of a release: ``X.Y.Z``, also for the Git tag name ``vX.Y.Z``."""
    tag = version.removeprefix("v")
    if RELEASE_VERSION.fullmatch(tag) is None:
        message = f"invalid release version {version!r}: expected X.Y.Z, vX.Y.Z, or X.Y.Z-beta.N"
        raise BundleError(message)
    if tag == NO_RELEASE:
        message = f"invalid release version {version!r}: {NO_RELEASE} is never published"
        raise BundleError(message)
    if len(f"v{tag}") > MAX_IMAGE_TAG_LENGTH:
        message = (
            f"invalid release version: the image tag v{tag} is longer than "
            f"{MAX_IMAGE_TAG_LENGTH} characters"
        )
        raise BundleError(message)
    return tag


def bundle_files(root: Path, version: str | None) -> dict[str, str]:
    """Every file of the bundle by name; ``version`` pins the images in .env.example."""
    env_example = _read(root, ENV_EXAMPLE)
    if version is not None:
        pinned = f"QDASH_VERSION={image_version(version)}\n"
        env_example = _replace_once(env_example, UNPINNED_VERSION, pinned, ENV_EXAMPLE)
    return {
        **compose_files(root),
        "compose.mcp-access.yaml": _read(root, "deploy/compose.mcp-access.yaml"),
        ".env.example": env_example,
        "README.md": _read(root, README),
    }


def bundle_archive(files: dict[str, str]) -> bytes:
    """Pack ``files`` under BUNDLE_DIR as a .tar.gz that depends only on their content."""
    buffer = io.BytesIO()
    # GzipFile, not tarfile's "w:gz", which records the current time and the output's name.
    with (
        gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=buffer, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar,
    ):
        for name in sorted(files):
            content = files[name].encode("utf-8")
            entry = tarfile.TarInfo(f"{BUNDLE_DIR}/{name}")
            entry.size = len(content)
            entry.mode = 0o644
            entry.mtime = 0
            entry.uid = entry.gid = 0
            entry.uname = entry.gname = ""
            tar.addfile(entry, io.BytesIO(content))
    return buffer.getvalue()


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--sync-deploy", action="store_true", help="write the generated Compose files in deploy/"
    )
    action.add_argument(
        "--check", action="store_true", help="fail when a generated file in deploy/ is out of date"
    )
    action.add_argument(
        "--archive", type=Path, metavar="PATH", help="write the bundle as a .tar.gz archive"
    )
    parser.add_argument(
        "--version", help="release to pin in the archive's .env.example, X.Y.Z or vX.Y.Z"
    )
    args = parser.parse_args(argv)
    if args.version is not None and args.archive is None:
        parser.error("--version needs --archive")
    return args


def _run(args: argparse.Namespace) -> int:
    if args.archive is not None:
        archive = bundle_archive(bundle_files(ROOT, args.version))
        args.archive.parent.mkdir(parents=True, exist_ok=True)
        args.archive.write_bytes(archive)
        sys.stdout.write(f"Wrote {args.archive}\n")
        return 0
    if args.sync_deploy:
        written = sync_deploy(ROOT)
        sys.stdout.write("".join(f"Wrote {path}\n" for path in written) or "deploy/ is current\n")
        return 0
    drifted = drifted_files(ROOT)
    if drifted:
        sys.stderr.write(
            f"Out of date: {', '.join(drifted)}. These files are generated from compose.yaml and "
            f"plugins/qdash-*/deploy/compose.yaml: edit those, then run `{SYNC_COMMAND}`.\n"
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the command line."""
    args = _parse_args(argv)
    try:
        return _run(args)
    except BundleError as error:
        sys.stderr.write(f"error: {error}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
