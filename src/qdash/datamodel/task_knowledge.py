"""Structured domain knowledge model for calibration tasks.

Provides a ``TaskKnowledge`` Pydantic model and a registry that maps task
class names to their knowledge entries.

Knowledge is layered (see ``task_knowledge_layers``): the enabled plugins'
``KnowledgeSpec`` sets, each a ``task-knowledge.json`` or a directory of Markdown
task directories, then the local ``config/task-knowledge/task-knowledge.json``
(cloned knowledge repo, built by that repo's ``generate.py``), which overrides
them all. The registry re-reads a source whenever its files change.

The registry lives in ``datamodel`` so that both the API container and
the workflow container can access it without cross-importing.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator

from qdash.datamodel.task_knowledge_layers import (
    KnowledgeLayer,
    KnowledgeSource,
    LayeredRegistry,
    clear_layer_caches,
    load_layer,
    local_source,
    plugin_sources,
    warn_once,
)

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)
TASK_KNOWLEDGE_SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


OUTCOMES = ("expected", "suboptimal", "anomalous", "apparatus")
"""Plot classification the evaluation model answers with (QCalEval's four outcomes)."""

VERDICTS = ("pass", "pass_with_note", "fail")
"""A human's decision about a result; separate from the plot's outcome."""

_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _strictly_inside(path: Path, root: Path) -> bool:
    """Whether the resolved ``path`` lies below the resolved ``root``, not at it."""
    return path != root and path.is_relative_to(root)


def _task_dir_under(root: Path, parts: tuple[str, ...]) -> Path | None:
    """``root/<parts>`` resolved, when it is a directory strictly inside ``root``.

    Entry names and categories come from data files, so a ``..`` segment, an absolute part,
    or a symlink that leaves ``root`` is refused.
    """
    if any(not part or part in {".", ".."} or "/" in part or "\\" in part for part in parts):
        return None
    candidate = root.joinpath(*parts)
    if not _strictly_inside(candidate.resolve(), root.resolve()) or not candidate.is_dir():
        return None
    return candidate


class KnowledgeFigure(BaseModel):
    """An image file in the knowledge repository, relative to the task directory."""

    alt: str = Field(default="", description="Alt text from ![alt](path)")
    path: str = Field(description="Path relative to the task directory")


class KnowledgeExample(BaseModel):
    """One expert-labeled plot: a demonstration for in-context evaluation."""

    id: str = Field(description="File stem under examples/")
    title: str
    date: str = ""
    chip: str = ""
    qid: str = ""
    outcome: str = Field(description="One of the four outcomes")
    fit_quality: str = Field(default="", description="good | marginal | poor")
    verdict: str = Field(default="", description="pass | pass_with_note | fail")
    source: str = ""
    status: str = Field(
        default="",
        description="The task's status code the example demonstrates (QCalEval Q6), e.g. SUCCESS",
    )
    suggested_range: str = Field(
        default="", description="The corrective range the example's status calls for, as text"
    )
    parameters: str = Field(
        default="", description="JSON of the values read from the example's plot (QCalEval Q5)"
    )
    figures: list[KnowledgeFigure] = Field(default_factory=list)
    diagnosis: str = Field(default="", description="The diagnosis the way the model should answer")

    def label(self) -> str:
        """The demonstration label shown after the example's figure."""
        parts = [f"Outcome: {self.outcome}"]
        if self.fit_quality:
            parts.append(f"Fit quality: {self.fit_quality}")
        if self.verdict:
            parts.append(f"Verdict: {self.verdict}")
        if self.status:
            parts.append(f"Status: {self.status}")
        return "\n".join([*parts, self.diagnosis]).strip()


class TaskReference(BaseModel):
    """The task's background the way QCalEval gives it before a plot, with the
    family-specific parts of its question templates.

    Derived from ``task.md``: the background from the intro and the expected
    plot, the status criteria from the expected plot and the common failures,
    the extraction schema from the parameters to extract.
    """

    background: str = Field(
        default="", description="Two to four sentences: what the experiment does, what success is"
    )
    guidance: list[str] = Field(
        default_factory=list, description="Points the significance question asks to explain"
    )
    parameters: dict[str, str] = Field(
        default_factory=dict, description="Extraction schema: parameter name -> JSON type"
    )
    statuses: dict[str, str] = Field(
        default_factory=dict,
        description="Decision criteria: status code -> criterion, SUCCESS first",
    )
    range_format: str | None = Field(
        default=None, description="How a suggested corrective range is written"
    )


_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^\s*[-*]\s+(.*)$")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[(])")


def _sections(background: str) -> tuple[str, dict[str, str]]:
    """The intro before the first ``##`` heading, and each section's text by lowercased heading."""
    intro: list[str] = []
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in background.splitlines():
        match = _HEADING_RE.match(line)
        if match:
            current = sections.setdefault(match.group(1).strip().lower(), [])
            continue
        (intro if current is None else current).append(line)
    return "\n".join(intro).strip(), {k: "\n".join(v).strip() for k, v in sections.items()}


def _paragraphs(text: str) -> list[str]:
    """Prose paragraphs of a section: bullet lists and blank lines left out."""
    paragraphs: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines or _BULLET_RE.match(lines[0]):
            continue
        paragraphs.append(" ".join(lines))
    return paragraphs


def _bullets(text: str) -> list[str]:
    """List items of a section, continuation lines joined."""
    items: list[str] = []
    for line in text.splitlines():
        match = _BULLET_RE.match(line)
        if match:
            items.append(match.group(1).strip())
        elif items and line.strip():
            items[-1] = f"{items[-1]} {line.strip()}"
    return items


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_RE.split(text) if s.strip()]


def _status_code(title: str) -> str:
    """``Low contrast (<70%)`` -> ``LOW_CONTRAST``."""
    bare = re.sub(r"\([^)]*\)", "", title)
    code = re.sub(r"[^A-Za-z0-9]+", "_", bare).strip("_").upper()
    return code or "FAILURE"


def _split_failure(item: str) -> tuple[str, str]:
    """A common-failure bullet as (title, criterion).

    ``Low contrast (<70%) — small amplitude; next: check readout`` and
    ``Short T1 (<20 μs): the curve flattens early; check TLS`` both split at
    their first separator; the criterion stops at the first ``;``.
    """
    for separator in (" \u2014 ", " \u2013 ", ": "):  # em dash, en dash, colon
        if separator in item:
            title, rest = item.split(separator, 1)
            break
    else:
        words = item.split()
        title, rest = " ".join(words[:4]), item
    criterion = rest.split(";", 1)[0].strip().rstrip(".")
    return title.strip(), criterion


def _parameter_type(description: str) -> str:
    lowered = description.lower()
    if "bool" in lowered:
        return "true | false"
    if re.search(r"\b(int|integer|count|number of)\b", lowered):
        return "int"
    return "float"


def derive_reference(name: str, background: str) -> TaskReference:
    """The QCalEval-style reference of a task from its ``task.md`` body."""
    intro, sections = _sections(background)
    expected = _paragraphs(sections.get("expected plot", ""))
    intro_paragraphs = _paragraphs(intro)
    pieces = [f"This is a {name} experiment:" if name else "This is a calibration experiment:"]
    if intro_paragraphs:
        pieces.append(intro_paragraphs[0])
    if expected:
        pieces.append(expected[0])
    text = " ".join(pieces).strip()
    if text.endswith(":"):
        text = text[:-1] + "."

    statuses: dict[str, str] = {}
    expected_sentences = _sentences(expected[0]) if expected else []
    success = next(
        (s for s in expected_sentences if re.match(r"a good result\b", s, re.IGNORECASE)), None
    )
    if success is not None and success != "":
        success = re.sub(r"^a good result\s*[:\uff1a]?\s*", "", success, flags=re.IGNORECASE)
    elif expected_sentences:
        success = expected_sentences[0]
    statuses["SUCCESS"] = (success or "The result matches the expected plot").rstrip(".")
    for item in _bullets(sections.get("common failures", "")):
        title, criterion = _split_failure(item)
        code = _status_code(title)
        if code in statuses:
            continue
        statuses[code] = criterion or title

    parameters: dict[str, str] = {}
    for item in _bullets(sections.get("parameters to extract", "")):
        if ":" not in item:
            continue
        pname, description = item.split(":", 1)
        pname = pname.strip().strip("`")
        if pname and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", pname):
            parameters[pname] = _parameter_type(description)

    return TaskReference(background=text, statuses=statuses, parameters=parameters)


NextActionKind = Literal["continue", "retry", "run_task", "request_human"]


class NextAction(BaseModel):
    """What an autonomous plan does after the evaluation reports one status.

    Declared in ``task.md``'s frontmatter under ``next_actions``, keyed by the
    status codes the evaluation offers for the task: ``SUCCESS`` plus one code per
    bullet under ``## Common failures``. A task without that section offers only
    ``SUCCESS``, so it cannot branch. The frontmatter never reaches the evaluation
    prompt.
    """

    model_config = ConfigDict(extra="ignore")

    action: NextActionKind = Field(description="continue, retry, run_task, or request_human")
    task: str | None = Field(default=None, description="The task to run next, for run_task")
    overrides: dict[str, float] = Field(
        default_factory=dict,
        description="Calibration input overrides for the next run (retry or run_task)",
    )
    suggested_range_parameter: str | None = Field(
        default=None,
        description=(
            "Input to set from the midpoint of the evaluation's suggested range, for retry; "
            "the session's override bounds still apply"
        ),
    )
    note: str = Field(default="", description="Why this step follows, for the reviewer")

    @model_validator(mode="after")
    def _shape(self) -> NextAction:
        if self.action == "run_task" and (self.task is None or self.task == ""):
            raise ValueError("next action run_task needs a task")
        if self.action != "run_task" and self.task is not None and self.task != "":
            raise ValueError(f"next action {self.action} takes no task")
        if self.action in {"continue", "request_human"} and (
            self.overrides
            or (self.suggested_range_parameter is not None and self.suggested_range_parameter != "")
        ):
            raise ValueError(f"next action {self.action} takes no overrides")
        return self


class TaskKnowledge(BaseModel):
    """What the knowledge repository says about one calibration task.

    The shape follows the QCalEval / Ising-Calibration papers: a prose
    background for the experiment (the task's ``task.md``) and labeled
    example plots. The category is the calibtasks package the task lives in.
    Old-format entries (summary, what_it_measures, ...) are read for their
    background only.
    """

    model_config = ConfigDict(extra="ignore")

    name: str = Field(description="Task name (e.g. CheckT1)")
    category: str = Field(default="", description="calibtasks package (e.g. one_qubit_coarse)")
    background: str = Field(
        default="", description="The task's task.md: what the experiment does and shows"
    )
    figures: list[KnowledgeFigure] = Field(
        default_factory=list, description="Figures task.md references"
    )
    examples: list[KnowledgeExample] = Field(default_factory=list)
    next_actions: dict[str, NextAction] = Field(
        default_factory=dict,
        description="Autonomous-plan step per evaluation status code, from the frontmatter",
    )

    # A draft's or a Markdown plugin's figures live in the entry's own directory.
    _task_dir: Path | None = PrivateAttr(default=None)
    # A plugin's task-knowledge.json resolves <category>/<name> against its own directory.
    _knowledge_root: Path | None = PrivateAttr(default=None)
    _backend: str | None = PrivateAttr(default=None)
    _source: str = PrivateAttr(default="")

    @model_validator(mode="before")
    @classmethod
    def _accept_previous_format(cls, data: Any) -> Any:
        if not isinstance(data, dict) or data.get("background") or not data.get("summary"):
            return data
        data = dict(data)
        parts = [data.get("summary", ""), data.get("what_it_measures", "")]
        data["background"] = "\n\n".join(p for p in parts if p)
        data.setdefault(
            "figures",
            [
                {"alt": img.get("alt_text", ""), "path": img.get("relative_path", "")}
                for img in data.get("images", [])
                if isinstance(img, dict) and img.get("relative_path")
            ],
        )
        return data

    @property
    def backend(self) -> str | None:
        """The backend the entry's source describes; ``None`` for every backend."""
        return self._backend

    @property
    def source(self) -> str:
        """Which layer supplied the entry, such as ``"local config"``; empty for a draft."""
        return self._source

    @property
    def summary(self) -> str:
        """The background's first paragraph, for listings."""
        return self.background.split("\n\n", 1)[0].strip()

    def reference(self) -> TaskReference:
        """The background and question-template parts for the evaluation model."""
        return derive_reference(self.name, self.background)

    def status_codes(self) -> tuple[str, ...]:
        """The Q6 statuses the evaluation offers for this task, in the order shown.

        The task's criteria replace the evaluator's built-in statuses, so these
        are exactly ``SUCCESS`` and the common-failure codes derived from task.md.
        """
        return tuple(self.reference().statuses)

    def next_action_problems(self) -> list[str]:
        """Why a ``next_actions`` entry can never apply: its key is not a status the evaluation offers."""
        offered = set(self.status_codes())
        return [
            f"next_actions.{code}: {self.name} evaluation never reports {code} "
            f"(it offers {', '.join(self.status_codes())})"
            for code in self.next_actions
            if code not in offered
        ]

    def to_prompt(self, *, include_examples: bool = False) -> str:
        """Render the task's reference text for a model: the background as written.

        Examples are appended as text only on request (the chat opens with
        them); the evaluation path shows them as figure + label pairs instead.
        """
        lines = [f"## Experiment: {self.name}", self.background.strip()]
        if include_examples and self.examples:
            lines += ["", "### Labeled examples"]
            for example in self.examples:
                lines.append(
                    f"- {example.title} ({example.outcome}"
                    + (f", {example.verdict}" if example.verdict else "")
                    + f"): {example.diagnosis}"
                )
        return "\n".join(lines).strip()

    # --- figures on disk ---

    def task_dir(self) -> Path | None:
        """The task's directory: its own, else under its source's or the cloned repository's."""
        if self._task_dir is not None:
            root = self._knowledge_root
            if root is not None and not _strictly_inside(self._task_dir.resolve(), root.resolve()):
                return None
            return self._task_dir if self._task_dir.is_dir() else None
        if self._knowledge_root is not None:
            candidates = [(self.name,)]
            if self.category:
                candidates.insert(0, (self.category, self.name))
            root = self._knowledge_root
            return next(
                (
                    path
                    for parts in candidates
                    if (path := _task_dir_under(root, parts)) is not None
                ),
                None,
            )
        repo_dir = _resolve_repo_dir()
        if repo_dir is None or not self.category:
            return None
        return _task_dir_under(repo_dir, (self.category, self.name))

    def figure_file(self, relative_path: str) -> Path | None:
        """Resolve a figure path inside the task directory; ``None`` if outside or missing.

        The figure must stay inside the task directory and, for a plugin's entry, inside the
        plugin's knowledge root, after symlinks are resolved.
        """
        task_dir = self.task_dir()
        if task_dir is None:
            return None
        candidate = (task_dir / relative_path.strip().lstrip("./")).resolve()
        if not _strictly_inside(candidate, task_dir.resolve()):
            return None
        root = self._knowledge_root
        if root is not None and not _strictly_inside(candidate, root.resolve()):
            return None
        return candidate if candidate.is_file() else None

    def load_figure(self, relative_path: str) -> tuple[bytes, str] | None:
        """Read a figure's bytes and media type."""
        file = self.figure_file(relative_path)
        if file is None:
            return None
        return file.read_bytes(), _MIME_BY_SUFFIX.get(
            file.suffix.lower(), "application/octet-stream"
        )

    def load_figure_base64(self, relative_path: str) -> tuple[str, str] | None:
        """A figure as (base64, media type), for JSON responses and model inputs."""
        loaded = self.load_figure(relative_path)
        if loaded is None:
            return None
        data, mime = loaded
        return base64.b64encode(data).decode("ascii"), mime


# ---------------------------------------------------------------------------
# Registry building (from generated JSON)
# ---------------------------------------------------------------------------


def _resolve_json_path() -> Path | None:
    """Locate ``task-knowledge.json`` under the config root.

    Checks ``config/task-knowledge/task-knowledge.json`` first (cloned
    knowledge repo), then falls back to ``config/task-knowledge.json``
    for backward compatibility.
    """
    from qdash.common.config.loader import ConfigLoader

    config_dir = ConfigLoader.get_config_dir()
    # Primary: inside the cloned knowledge repo directory
    repo_path = config_dir / "task-knowledge" / "task-knowledge.json"
    if repo_path.is_file():
        return repo_path
    # Fallback: legacy location at config root
    legacy_path = config_dir / "task-knowledge.json"
    if legacy_path.is_file():
        return legacy_path
    return None


def _resolve_repo_dir() -> Path | None:
    """Locate the cloned task-knowledge repository directory, if available."""
    from qdash.common.config.loader import ConfigLoader

    repo_dir = ConfigLoader.get_config_dir() / "task-knowledge"
    if repo_dir.is_dir():
        return repo_dir

    json_path = _resolve_json_path()
    if json_path is not None and json_path.parent.name == "task-knowledge":
        return json_path.parent

    return None


def build_registry_from_json(json_path: Path) -> dict[str, TaskKnowledge]:
    """Read a ``task-knowledge.json`` document into entries by task name.

    Raises:
        ValueError: The document or an entry is malformed, or its schema version unknown.
    """
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("task-knowledge.json must contain an object")  # noqa: TRY004 - invalid registry data; callers expect ValueError
    if "schema_version" in raw or "tasks" in raw:
        version = raw.get("schema_version")
        if version != TASK_KNOWLEDGE_SCHEMA_VERSION:
            raise ValueError(f"unsupported task-knowledge schema_version: {version!r}")
        raw = raw.get("tasks")
        if not isinstance(raw, dict):
            raise ValueError("task-knowledge.json tasks must contain an object")
    registry: dict[str, TaskKnowledge] = {}
    for name, data in raw.items():
        if not isinstance(data, dict):
            raise ValueError(f"task-knowledge entry {name!r} must contain an object")  # noqa: TRY004 - invalid registry data; callers expect ValueError
        registry[name] = TaskKnowledge(**data)
    logger.info("Loaded %d task knowledge entries from %s", len(registry), json_path)
    return registry


# The registry follows its sources on disk: it is rebuilt whenever a source's
# identity (paths, mtimes, sizes) changes, so ``scripts/knowledge-pull.sh`` on the host
# reaches every API worker without a restart.
_REGISTRY_CACHE: tuple[tuple[object, ...] | None, LayeredRegistry | dict[str, TaskKnowledge]] = (
    None,
    {},
)
_WARNED_MISSING = False
_LAYER_CACHE: dict[KnowledgeSource, tuple[tuple[object, ...], KnowledgeLayer]] = {}


def clear_task_knowledge_cache() -> None:
    """Forget the registry, loaded layers, and resolved plugin roots; for tests and reloads."""
    global _REGISTRY_CACHE, _WARNED_MISSING
    _REGISTRY_CACHE = (None, {})
    _WARNED_MISSING = False
    _LAYER_CACHE.clear()
    clear_layer_caches()


def _layer(source: KnowledgeSource, signature: tuple[object, ...]) -> KnowledgeLayer | None:
    cached = _LAYER_CACHE.get(source)
    if cached is not None and cached[0] == signature:
        return cached[1]
    try:
        layer = load_layer(source)
    except Exception as error:
        if source.raise_errors:
            raise
        warn_once(source.label, f"{type(error).__name__}: {error}")
        return None
    _LAYER_CACHE[source] = (signature, layer)
    return layer


def _sources() -> list[KnowledgeSource]:
    sources = plugin_sources()
    json_path = _resolve_json_path()
    if json_path is not None:
        sources.append(local_source(json_path))
    return sources


def _layered_registry() -> LayeredRegistry:
    global _REGISTRY_CACHE, _WARNED_MISSING
    sources = _sources()
    if not sources and not _WARNED_MISSING:
        logger.warning(
            "task-knowledge.json not found; to fetch it, set KNOWLEDGE_REPO_URL in .env and run "
            "'python3 scripts/run_with_compose_env.py KNOWLEDGE_REPO_URL GITHUB_USER GITHUB_TOKEN "
            "-- sh scripts/knowledge-pull.sh' in the checkout"
        )
        _WARNED_MISSING = True
    signed: list[tuple[KnowledgeSource, tuple[object, ...]]] = []
    for source in sources:
        try:
            signed.append((source, source.signature()))
        except OSError as error:
            if source.raise_errors:
                raise
            warn_once(source.label, f"{type(error).__name__}: {error}")
    key = tuple((source, signature) for source, signature in signed)
    cached_key, cached = _REGISTRY_CACHE
    if cached_key == key and isinstance(cached, LayeredRegistry):
        return cached
    layers = tuple(
        layer for source, signature in signed if (layer := _layer(source, signature)) is not None
    )
    registry = LayeredRegistry(layers)
    _REGISTRY_CACHE = (key, registry)
    return registry


def _default_backend() -> str | None:
    from qdash.common.config.plugins import get_default_backend

    try:
        return get_default_backend() or None
    except Exception as error:
        warn_once("config/app/plugins.yaml", f"default backend unknown: {type(error).__name__}")
        return None


def _lookup_scope(registry: LayeredRegistry, backend: str | None) -> tuple[str | None, bool]:
    """The backend a lookup sees and whether it falls back to any backend.

    Without ``backend``, a lookup sees the default backend's layers and falls back to any
    backend's, so callers that do not know the backend still find every task.
    """
    if backend is not None:
        return backend, False
    if not registry.scoped_backends:
        return None, True
    return _default_backend(), True


def parse_task_dir(task_dir: Path, *, category: str = "") -> tuple[TaskKnowledge | None, list[str]]:
    """Parse one task directory with the knowledge repository's own generator.

    The same parser builds ``task-knowledge.json``, so a draft reads exactly as
    the published entry would. Without a checkout holding ``generate.py``, the
    built-in reader of the same layout parses it. Returns the entry, ``None``
    when the parser rejects it, and the parser's warnings. Figures resolve
    inside ``task_dir``.

    Raises:
        RuntimeError: The checkout's generator cannot be loaded or answers with an
            unknown schema version.
    """
    import importlib.util

    repo_dir = _resolve_repo_dir()
    generator = repo_dir / "generate.py" if repo_dir is not None else None
    if generator is None or not generator.is_file():
        return _parse_task_dir_builtin(task_dir, category=category)
    spec = importlib.util.spec_from_file_location("_task_knowledge_generate", generator)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {generator}")
    # A fresh module per call: the generator collects warnings in a module-level list.
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if hasattr(module, "parse_task_dir"):
        result = module.parse_task_dir(task_dir, category)
        if isinstance(result, dict):
            version = result.get("schema_version")
            if version != TASK_KNOWLEDGE_SCHEMA_VERSION:
                raise RuntimeError(f"unsupported task-knowledge schema_version: {version!r}")
            entry = result.get("entry")
            raised = result.get("warnings", [])
        else:
            # Public parsers deployed before the versioned result returned a tuple.
            entry, raised = result
    else:
        # Checkouts from before the public entry point.
        entry = module._parse_task(task_dir, category)
        raised = getattr(module, "warnings", [])
    warnings = [str(warning) for warning in raised]
    if not entry:
        return None, warnings
    knowledge = TaskKnowledge(**entry)
    knowledge._task_dir = task_dir
    return knowledge, warnings


def _parse_task_dir_builtin(
    task_dir: Path, *, category: str
) -> tuple[TaskKnowledge | None, list[str]]:
    from qdash.datamodel.task_knowledge_markdown import parse_markdown_task_dir

    entry, warnings = parse_markdown_task_dir(task_dir, category)
    if entry is None:
        return None, warnings
    try:
        knowledge = TaskKnowledge(**entry)
    except ValidationError as error:
        return None, [*warnings, f"{task_dir.name}: {error.error_count()} invalid field(s)"]
    knowledge._task_dir = task_dir
    return knowledge, warnings


def get_task_knowledge(task_name: str, *, backend: str | None = None) -> TaskKnowledge | None:
    """Look up TaskKnowledge by task class name.

    With ``backend``, the entry comes from that backend's or a backend-agnostic layer, so two
    backends' tasks of one name never mix. Without it, the default backend's layers are
    preferred and any backend's entry is the fallback.
    """
    registry = _layered_registry()
    scope, any_backend = _lookup_scope(registry, backend)
    return registry.get(task_name, backend=scope, any_backend=any_backend)


def list_all_task_knowledge(*, backend: str | None = None) -> list[TaskKnowledge]:
    """Return one entry per task name, resolved as :func:`get_task_knowledge` does."""
    registry = _layered_registry()
    scope, any_backend = _lookup_scope(registry, backend)
    entries = (
        registry.get(name, backend=scope, any_backend=any_backend)
        for name in registry.names(backend=scope, any_backend=any_backend)
    )
    return [entry for entry in entries if entry is not None]


def get_task_knowledge_repo_metadata() -> tuple[str | None, str | None]:
    """Return the configured knowledge repo URL and current commit if available."""
    repo_url = os.getenv("KNOWLEDGE_REPO_URL") or None
    repo_dir = _resolve_repo_dir()
    if repo_dir is None:
        return repo_url, None

    from git import Repo
    from git.exc import GitError, InvalidGitRepositoryError, NoSuchPathError

    try:
        repo = Repo(repo_dir)
        if repo_url is None and repo.remotes:
            repo_url = next(
                (cast("str", remote.url) for remote in repo.remotes if remote.url), None
            )
        return repo_url, cast("str", repo.head.commit.hexsha)
    except (GitError, InvalidGitRepositoryError, NoSuchPathError, ValueError):
        return repo_url, None


# Category = the calibtasks package the task lives in → display name.
CATEGORY_DISPLAY_NAMES: dict[str, str] = {
    "box_setup": "Box Setup",
    "system": "System",
    "cw": "CW Characterization",
    "measurement": "Measurement",
    "one_qubit_coarse": "One-Qubit Coarse",
    "one_qubit_fine": "One-Qubit Fine",
    "two_qubit": "Two-Qubit",
    "benchmark": "Benchmark",
    "analysis": "Analysis",
}


def get_task_category_dir(task_name: str, *, backend: str | None = None) -> str:
    """The calibtasks package a task's knowledge lives under, or ``"other"``."""
    entry = get_task_knowledge(task_name, backend=backend)
    return entry.category if entry and entry.category else "other"
