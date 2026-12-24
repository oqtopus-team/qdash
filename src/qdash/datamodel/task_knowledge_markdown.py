"""Built-in reader of Markdown task-knowledge directories.

It reads the layout of the task-knowledge repository (qiqb-osaka/qdash-task-knowledge) the way
that repository's ``generate.py`` does: ``<category>/<TaskName>/task.md`` (or the legacy
``index.md``) with optional YAML frontmatter, a free-form background, and labeled examples
under ``examples/*.md``. QDash uses it for knowledge plugins that ship Markdown instead of a
generated ``task-knowledge.json``, and for drafts when no checkout with ``generate.py`` is
present. The entries it returns have the same shape and warnings as the generator's.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "TASK_MARKDOWN_FILES",
    "MarkdownTaskParser",
    "is_task_dir",
    "parse_markdown_task_dir",
    "read_markdown_tree",
]

TASK_FILE = "task.md"
LEGACY_TASK_FILE = "index.md"
TASK_MARKDOWN_FILES = (TASK_FILE, LEGACY_TASK_FILE)
SKIP_DIRS = frozenset({".git", ".github", "node_modules", "__pycache__", "tests"})

OUTCOMES = ("expected", "suboptimal", "anomalous", "apparatus")
VERDICTS = ("pass", "pass_with_note", "fail")
FIT_QUALITIES = ("good", "marginal", "poor")
PROFILE = "qdash-calibration/v1"
TASK_TYPE = "qdash.calibration-task"
EXAMPLE_TYPE = "qdash.calibration-example"

TEMPLATE_HEADINGS = ("Expected plot", "Common failures", "Parameters to extract")
REQUIRED_HEADINGS = ("Expected plot",)
EXAMPLE_META = (
    "date",
    "chip",
    "qid",
    "outcome",
    "fit_quality",
    "verdict",
    "source",
    "status",
    "suggested_range",
    "parameters",
)

_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_META_RE = re.compile(r"^-\s+([a-z_]+):\s*(.*)$")
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)(.*)\Z", re.DOTALL)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def is_task_dir(path: Path) -> bool:
    """Whether ``path`` is a task directory: it holds ``task.md`` or ``index.md``."""
    return path.is_dir() and any((path / name).is_file() for name in TASK_MARKDOWN_FILES)


def _text_metadata(value: object) -> str:
    """Serialize a YAML scalar without leaking Python representations."""
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)):
        return str(value)
    return ""


class _UnsupportedValueError(ValueError):
    """A YAML value that has no JSON form."""


def _json_value(value: object) -> object:
    """``value`` with YAML-only types turned into JSON ones: dates become ISO strings.

    Raises:
        _UnsupportedValueError: A value (such as a set or binary) has no JSON form.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {_json_key(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    msg = f"a {type(value).__name__} value, which has no JSON form"
    raise _UnsupportedValueError(msg)


def _json_key(key: object) -> str:
    if isinstance(key, (date, datetime)):
        return key.isoformat()
    if isinstance(key, (str, int, float, bool)) or key is None:
        return json.dumps(key) if not isinstance(key, str) else key
    msg = f"a {type(key).__name__} key, which has no JSON form"
    raise _UnsupportedValueError(msg)


def _split_sections(lines: list[str]) -> tuple[str | None, str, dict[str, str]]:
    """Return (H1 title, text before the first H2, {lowercased H2 heading: body})."""
    title: str | None = None
    h2_indices: list[int] = []
    for index, line in enumerate(lines):
        if line.startswith("# ") and title is None:
            title = line[2:].strip()
        elif line.startswith("## "):
            h2_indices.append(index)
    first_h2 = h2_indices[0] if h2_indices else len(lines)
    start = 0
    for index, line in enumerate(lines[:first_h2]):
        if line.startswith("# "):
            start = index + 1
            break
    intro = "\n".join(lines[start:first_h2]).strip()
    sections: dict[str, str] = {}
    for position, h2 in enumerate(h2_indices):
        end = h2_indices[position + 1] if position + 1 < len(h2_indices) else len(lines)
        sections[lines[h2][3:].strip().lower()] = "\n".join(lines[h2 + 1 : end]).strip()
    return title, intro, sections


def _strip_comments(text: str) -> str:
    """Drop HTML comments (writers' hints) and the headings they leave empty."""
    text = _COMMENT_RE.sub("", text)
    text = re.sub(r"^## [^\n]*\n\s*(?=^## |\Z)", "", text, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _strip_images(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not _IMAGE_RE.fullmatch(line.strip())
    ).strip()


@dataclass
class MarkdownTaskParser:
    """Parse task directories, collecting the warnings each problem raises."""

    warnings: list[str] = field(default_factory=list)

    def warn(self, message: str) -> None:
        """Record a problem; the entry is still returned unless the caller rejects it."""
        self.warnings.append(message)

    def _read_markdown(self, path: Path, label: str) -> tuple[dict[str, Any], str] | None:
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---"):
            return {}, text
        match = _FRONTMATTER_RE.match(text)
        if match is None:
            self.warn(f"{label}: malformed YAML frontmatter")
            return None
        try:
            loaded = yaml.safe_load(match.group(1))
        except yaml.YAMLError as error:
            self.warn(f"{label}: invalid YAML frontmatter: {error}")
            return None
        if loaded is None:
            return {}, match.group(2)
        if isinstance(loaded, dict) and all(isinstance(key, str) for key in loaded):
            return loaded, match.group(2)
        self.warn(f"{label}: YAML frontmatter must be a mapping with string keys")
        return None

    def _validate_profile(self, metadata: dict[str, Any], expected_type: str, label: str) -> None:
        if metadata.get("type") != expected_type:
            self.warn(f"{label}: frontmatter 'type' must be '{expected_type}'")
        if metadata.get("profile") != PROFILE:
            self.warn(f"{label}: frontmatter 'profile' must be '{PROFILE}'")

    def _images(self, text: str, base_dir: Path, label: str) -> list[dict[str, str]]:
        found: list[dict[str, str]] = []
        for alt, raw in _IMAGE_RE.findall(text):
            rel = raw.strip()
            if rel.startswith(("http://", "https://", "data:")):
                self.warn(f"{label}: remote or inline image skipped: {rel[:60]}")
                continue
            if not (base_dir / rel).is_file():
                self.warn(f"{label}: image not found: {rel}")
                continue
            found.append({"alt": alt.strip(), "path": rel.removeprefix("./")})
        return found

    def _serialize_parameters(self, parameters: object, label: str) -> str:
        """The example's ``parameters`` as JSON text; ``""`` with a warning when unusable."""
        if parameters is None or isinstance(parameters, (str, int, float, bool, date, datetime)):
            return _text_metadata(parameters)
        if not isinstance(parameters, dict):
            if isinstance(parameters, (list, tuple)):
                self.warn(f"{label}: parameters must be a mapping of values; ignored")
            else:
                kind = type(parameters).__name__
                self.warn(
                    f"{label}: parameters hold a {kind} value, which has no JSON form; ignored"
                )
            return ""
        try:
            normalized = _json_value(parameters)
        except _UnsupportedValueError as error:
            self.warn(f"{label}: parameters hold {error}; ignored")
            return ""
        return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))

    def parse_example(self, path: Path, task_dir: Path) -> dict[str, Any] | None:
        """One labeled example, or ``None`` when it lacks an outcome, figure, or diagnosis."""
        label = f"{task_dir.name}/examples/{path.name}"
        document = self._read_markdown(path, label)
        if document is None:
            return None
        frontmatter, markdown = document
        if frontmatter:
            self._validate_profile(frontmatter, EXAMPLE_TYPE, label)
        title, intro, sections = _split_sections(markdown.splitlines())
        if title is None:
            self.warn(f"{label}: no H1 title")
            return None
        meta: dict[str, object] = dict(frontmatter)
        body_lines: list[str] = []
        for line in intro.splitlines():
            match = _META_RE.match(line)
            if match and match.group(1) in EXAMPLE_META:
                meta[match.group(1)] = match.group(2).strip()
            elif match:
                self.warn(f"{label}: unknown metadata '{match.group(1)}'")
            else:
                body_lines.append(line)
        for heading in sections:
            self.warn(f"{label}: examples take no sections; '{heading}' ignored")
        body = "\n".join(body_lines)
        figures = self._images(body, path.parent, label)
        diagnosis = _strip_images(body)
        outcome = _text_metadata(meta.get("outcome"))
        if outcome not in OUTCOMES:
            self.warn(f"{label}: outcome '{outcome}' must be one of {', '.join(OUTCOMES)}")
            return None
        verdict = _text_metadata(meta.get("verdict"))
        fit_quality = _text_metadata(meta.get("fit_quality"))
        if verdict and verdict not in VERDICTS:
            self.warn(f"{label}: verdict '{verdict}' must be one of {', '.join(VERDICTS)}")
        if fit_quality and fit_quality not in FIT_QUALITIES:
            self.warn(
                f"{label}: fit_quality '{fit_quality}' must be one of {', '.join(FIT_QUALITIES)}"
            )
        if not figures:
            self.warn(f"{label}: an example needs at least one figure")
            return None
        if not diagnosis:
            self.warn(f"{label}: an example needs a diagnosis paragraph")
            return None
        serialized = self._serialize_parameters(meta.get("parameters"), label)
        return {
            "id": path.stem,
            "title": title,
            "date": _text_metadata(meta.get("date")),
            "chip": _text_metadata(meta.get("chip")),
            "qid": _text_metadata(meta.get("qid")),
            "outcome": outcome,
            "fit_quality": fit_quality,
            "verdict": verdict,
            "source": _text_metadata(meta.get("source")),
            "status": _text_metadata(meta.get("status")),
            "suggested_range": _text_metadata(meta.get("suggested_range")),
            "parameters": serialized,
            "figures": [
                {"alt": f["alt"], "path": f"examples/{f['path'].lstrip('./')}"} for f in figures
            ],
            "diagnosis": diagnosis,
        }

    def _check_template(self, label: str, intro: str, sections: dict[str, str]) -> None:
        if not _strip_comments(intro):
            self.warn(
                f"{label}: no intro under the title (what the experiment does, what the plot shows)"
            )
        allowed: list[str] = [heading.lower() for heading in TEMPLATE_HEADINGS]
        found = list(sections)
        for heading in found:
            if heading not in allowed:
                self.warn(
                    f"{label}: '## {heading}' is not a template heading "
                    f"({', '.join(TEMPLATE_HEADINGS)})"
                )
        for heading in REQUIRED_HEADINGS:
            if heading.lower() not in found:
                self.warn(f"{label}: missing '## {heading}'")
        positions = [allowed.index(heading) for heading in found if heading in allowed]
        if positions != sorted(positions):
            self.warn(f"{label}: headings out of template order ({', '.join(TEMPLATE_HEADINGS)})")

    def parse_task(self, task_dir: Path, category: str) -> dict[str, Any] | None:
        """One task's knowledge entry, or ``None`` when its Markdown cannot be read."""
        label = f"{category}/{task_dir.name}"
        task_path = next(
            (task_dir / name for name in TASK_MARKDOWN_FILES if (task_dir / name).is_file()), None
        )
        if task_path is None:
            self.warn(f"{label}: {TASK_FILE} is missing")
            return None
        document = self._read_markdown(task_path, label)
        if document is None:
            return None
        metadata, markdown = document
        if task_path.name == TASK_FILE:
            self._validate_profile(metadata, TASK_TYPE, label)
        lines = markdown.splitlines()
        title, intro, sections = _split_sections(lines)
        if title is None:
            self.warn(f"{label}: no H1 title")
            return None
        if title != task_dir.name:
            self.warn(f"{label}: H1 '{title}' differs from the directory name")
        if metadata:
            if metadata.get("name") != task_dir.name:
                self.warn(f"{label}: frontmatter 'name' must be '{task_dir.name}'")
            if category and metadata.get("category") != category:
                self.warn(f"{label}: frontmatter 'category' must be '{category}'")
        self._check_template(label, intro, sections)
        # Everything after the title is the background, headings included.
        body_start = next(i for i, line in enumerate(lines) if line.startswith("# ")) + 1
        body = _strip_comments("\n".join(lines[body_start:]))
        entry: dict[str, Any] = {
            "name": title,
            "category": category,
            "background": _strip_images(body),
            "figures": self._images(body, task_dir, label),
            "examples": [],
        }
        if isinstance(metadata.get("next_actions"), dict):
            entry["next_actions"] = metadata["next_actions"]
        if not entry["background"]:
            self.warn(f"{label}: no background text under the title")
        examples_dir = task_dir / "examples"
        if examples_dir.is_dir():
            for path in sorted(examples_dir.glob("*.md")):
                example = self.parse_example(path, task_dir)
                if example is not None:
                    entry["examples"].append(example)
        return entry


def parse_markdown_task_dir(
    task_dir: Path, category: str = ""
) -> tuple[dict[str, Any] | None, list[str]]:
    """Parse one task directory; return its entry (``None`` when rejected) and warnings."""
    parser = MarkdownTaskParser()
    return parser.parse_task(task_dir, category), parser.warnings


def read_markdown_tree(root: Path) -> tuple[list[tuple[Path, dict[str, Any]]], list[str]]:
    """Parse every task directory under ``root``, in sorted order.

    ``root`` holds ``<category>/<TaskName>/task.md`` directories, ``<TaskName>/task.md``
    directories (no category), or both. Returns each entry with its task directory, and the
    warnings. A later task of the same name is returned too; the caller decides precedence.
    """
    parser = MarkdownTaskParser()
    found: list[tuple[Path, dict[str, Any]]] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name in SKIP_DIRS or child.name.startswith("."):
            continue
        if is_task_dir(child):
            candidates = [(child, "")]
        else:
            candidates = [(task_dir, child.name) for task_dir in sorted(child.iterdir())]
        for task_dir, category in candidates:
            if not is_task_dir(task_dir):
                continue
            try:
                entry = parser.parse_task(task_dir, category)
            except (OSError, UnicodeDecodeError) as error:
                parser.warn(f"{category}/{task_dir.name}: cannot be read: {type(error).__name__}")
                continue
            if entry is not None:
                found.append((task_dir, entry))
    return found, parser.warnings
