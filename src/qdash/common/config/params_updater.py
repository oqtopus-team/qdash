"""Mapped Qubex YAML persistence shared by the API and workflow runtime."""

from __future__ import annotations

import contextlib
import logging
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from filelock import FileLock
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from qdash.common.config.loader import ConfigLoader
from qdash.datamodel.task import ParameterModel

if TYPE_CHECKING:
    from collections.abc import Generator

logger = logging.getLogger(__name__)

QUBITS_PER_MUX = 4

# Qubex ConfigLoader stores frequencies in GHz and times in ns, and converts a params
# file's data by its ``meta.unit``. Scales are relative to Hz and ns so every ratio
# between two units is an exact power of ten.
_FREQUENCY_UNIT_SCALES: dict[str, float] = {"hz": 1.0, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}
# QDash writes microseconds with Greek mu (U+03BC); Qubex accepts "us" and the
# micro sign (U+00B5). All three are accepted as a parameter unit, but a params
# file must declare one Qubex recognizes.
_TIME_UNIT_SCALES: dict[str, float] = {
    "s": 1e9,
    "ms": 1e6,
    "us": 1e3,
    "\u00b5s": 1e3,
    "\u03bcs": 1e3,
    "ns": 1.0,
}
_QUBEX_UNRECOGNIZED_FILE_UNITS: frozenset[str] = frozenset({"\u03bcs"})
_UNIT_FAMILIES: dict[str, tuple[dict[str, float], str]] = {
    "frequency": (_FREQUENCY_UNIT_SCALES, "GHz"),
    "time": (_TIME_UNIT_SCALES, "ns"),
}


def _resolve_unit(unit: str) -> tuple[str, float] | None:
    """Return the unit family and scale of a frequency or time unit, if it is one."""
    key = unit.strip().lower()
    for family, (scales, _) in _UNIT_FAMILIES.items():
        if key in scales:
            return family, scales[key]
    return None


def _scale_value(value: float, from_scale: float, to_scale: float) -> float:
    # Multiply or divide by an exact power of ten so the result is rounded only once.
    if from_scale >= to_scale:
        return value * (from_scale / to_scale)
    return value / (to_scale / from_scale)


def convert_param_value_for_yaml(
    value: float | int | str,
    param_unit: str | None,
    file_unit: str | None,
) -> float | int | str:
    """Convert a parameter value into the unit a Qubex params file expects.

    A file that declares ``meta.unit`` receives the value in that unit. A file
    without one is read by Qubex in its base units, so frequencies are written
    in GHz and times in ns. Values whose unit is not a frequency or time unit,
    such as ``a.u.`` or ``dB``, are written unchanged.
    """
    if isinstance(value, str) or param_unit is None:
        return value
    source = _resolve_unit(param_unit)
    if source is None:
        return value
    family, from_scale = source
    scales, base_unit = _UNIT_FAMILIES[family]
    target_unit = file_unit.strip() if file_unit is not None else ""
    if not target_unit:
        return _scale_value(float(value), from_scale, scales[base_unit.lower()])
    if target_unit.lower() in _QUBEX_UNRECOGNIZED_FILE_UNITS:
        raise ValueError(
            f"Params file meta.unit {target_unit!r} uses Greek mu (U+03BC), which Qubex "
            "does not recognize; declare 'us' or '\u00b5s' (U+00B5) instead"
        )
    target = _resolve_unit(target_unit)
    if target is None or target[0] != family:
        raise ValueError(f"Cannot convert {param_unit!r} to the params file unit {target_unit!r}")
    return _scale_value(float(value), from_scale, target[1])


def represent_none(representer: Any, _: Any) -> Any:
    """Preserve explicit YAML nulls when updating a parameter file."""
    return representer.represent_scalar("tag:yaml.org,2002:null", "null")


def _load_params_updater_settings() -> dict[str, Any]:
    workflow_settings = ConfigLoader.load_workflow()
    settings = workflow_settings.get("params_updater", {})
    if not isinstance(settings, dict):
        return {}
    return settings


def _validate_yaml_file_name(file_name: str) -> str:
    normalized = file_name.strip()
    path = Path(normalized)
    if not normalized or path.name != normalized or path.suffix != ".yaml":
        raise ValueError(f"Invalid params updater YAML file name: {file_name!r}")
    return normalized


def _load_param_file_map() -> dict[str, str]:
    settings = _load_params_updater_settings()
    value = settings.get("parameter_file_map")
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("workflow.params_updater.parameter_file_map must be a mapping")

    result: dict[str, str] = {}
    for parameter_name, file_name in value.items():
        if not isinstance(parameter_name, str) or not isinstance(file_name, str):
            raise ValueError(
                "workflow.params_updater.parameter_file_map must map strings to strings"
            )
        result[parameter_name] = _validate_yaml_file_name(file_name)
    return result


def _load_extra_file_map() -> dict[str, list[str]]:
    settings = _load_params_updater_settings()
    value = settings.get("extra_file_map")
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("workflow.params_updater.extra_file_map must be a mapping")

    result: dict[str, list[str]] = {}
    for parameter_name, file_names in value.items():
        if not isinstance(parameter_name, str) or not isinstance(file_names, list):
            raise ValueError("workflow.params_updater.extra_file_map must map strings to lists")
        if not all(isinstance(file_name, str) for file_name in file_names):
            raise ValueError("workflow.params_updater.extra_file_map values must be string lists")
        result[parameter_name] = [_validate_yaml_file_name(file_name) for file_name in file_names]
    return result


def _load_mux_file_names() -> frozenset[str]:
    settings = _load_params_updater_settings()
    value = settings.get("mux_file_names")
    if value is None:
        return frozenset()
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise ValueError("workflow.params_updater.mux_file_names must be a string list")
    return frozenset(_validate_yaml_file_name(name) for name in value)


@dataclass
class _FieldUndo:
    """One YAML key an apply wrote, read under the same lock as the write."""

    had_value: bool
    previous: Any
    written: Any


@dataclass
class _FileUndo:
    """What an apply changed in one params file."""

    existed: bool
    previous_data: dict[Any, Any]
    added_unit: str | None = None
    fields: dict[str | int, _FieldUndo] = field(default_factory=dict)


@dataclass
class ParamsApplyRecord:
    """Undo information for the YAML keys one apply wrote.

    ``YamlParamsUpdater.apply`` fills the record as each write lands, so a
    caller still holds what was written when the apply fails part way.
    """

    files: dict[str, _FileUndo] = field(default_factory=dict)


@dataclass(frozen=True)
class ParamsRollbackResult:
    """Outcome of a field-aware rollback.

    ``conflicts`` lists the keys and units left in place because another
    writer changed them after the apply wrote them.
    """

    restored: tuple[str, ...] = ()
    removed_files: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()


class ParamsUpdater(Protocol):
    """Protocol for backend-specific parameter updaters."""

    def snapshot(self, qid: str, output_parameters: dict[str, Any]) -> dict[str, bytes | None]: ...

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]: ...

    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]: ...

    def rollback(self, record: ParamsApplyRecord) -> ParamsRollbackResult: ...

    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]: ...

    def restore(self, snapshot: dict[str, bytes | None]) -> None: ...


def resolve_param_yaml_file_names(output_parameters: dict[str, Any]) -> set[str]:
    """Resolve params YAML files addressed by output parameter names.

    This intentionally does not check whether the YAML value would change. Task
    execution may have already updated local params files before finish-time
    GitHub push, but the same files still need to be included in the batch push
    candidate list.
    """
    param_file_map = _load_param_file_map()
    extra_file_map = _load_extra_file_map()

    file_names: set[str] = set()
    for parameter_name in output_parameters:
        file_name = param_file_map.get(parameter_name)
        if file_name is not None:
            file_names.add(file_name)
        file_names.update(extra_file_map.get(parameter_name, []))
    return file_names


class YamlParamsUpdater:
    """Synchronize calibration results with Qubex params YAML files."""

    def __init__(self, params_dir: Path | None = None, label: str | None = None) -> None:
        self._params_dir = params_dir
        self._label = label
        self._locks: dict[Path, FileLock] = {}
        self._param_file_map = _load_param_file_map()
        self._extra_file_map = _load_extra_file_map()
        self._mux_file_names = _load_mux_file_names()
        self._yaml = YAML(typ="rt")
        self._yaml.preserve_quotes = True
        self._yaml.width = None
        self._yaml.indent(mapping=2, sequence=4, offset=2)
        self._yaml.representer.add_representer(type(None), represent_none)

    def _resolve_params_dir(self) -> Path | None:
        return self._params_dir

    def _resolve_qubit_label(self, qid: str) -> str | None:
        return self._label

    def _file_lock(self, path: Path) -> FileLock:
        # Reuse the instance so snapshot/update/verify/restore can re-enter locks.
        if path not in self._locks:
            self._locks[path] = FileLock(path, timeout=10)
        return self._locks[path]

    @contextlib.contextmanager
    def applied(self, qid: str, parameters: dict[str, Any]) -> Generator[None, None, None]:
        """Hold target locks through verification and the caller's DB commit.

        Unmapped diagnostic outputs stay in the database. Restore the original
        files if either YAML persistence or the caller's commit fails.
        """
        mapped = {
            key: value
            for key, value in parameters.items()
            if self._resolve_file_names({key: value})
        }
        if not mapped:
            yield
            return
        params_dir = self._resolve_params_dir()
        if params_dir is None or not params_dir.is_dir():
            raise ValueError("Qubex params directory is not available")
        targets = self._resolve_file_names(mapped)
        for key, param in mapped.items():
            value = self._extract_value(param)
            if value is None or (isinstance(value, float) and not math.isfinite(value)):
                raise ValueError(f"Parameter '{key}' has no finite YAML value")
        with contextlib.ExitStack() as stack:
            for name in sorted(targets):
                stack.enter_context(self._file_lock(params_dir / (name + ".lock")))
            snapshot = self.snapshot(qid, mapped)
            try:
                self.update(qid, mapped)
                if self.verify(qid, mapped) != targets:
                    raise RuntimeError("Backend verification did not cover all target files")
                yield
            except Exception:
                try:
                    self.restore(snapshot)
                except Exception as exc:
                    raise RuntimeError("Manual update failed and YAML rollback failed") from exc
                raise

    def snapshot(self, qid: str, output_parameters: dict[str, Any]) -> dict[str, bytes | None]:
        """Capture mapped files, using None for files that do not yet exist."""
        params_dir = self._resolve_params_dir()
        if params_dir is None:
            raise ValueError("Qubex params directory is not available")

        snapshots: dict[str, bytes | None] = {}
        for file_name in sorted(self._resolve_file_names(output_parameters)):
            file_path = params_dir / file_name
            lock_path = file_path.with_suffix(file_path.suffix + ".lock")
            lock_path.touch(exist_ok=True)
            with self._file_lock(lock_path):
                try:
                    snapshots[file_name] = file_path.read_bytes()
                except FileNotFoundError:
                    snapshots[file_name] = None
        return snapshots

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        """Write mapped values; the ordinary path used by workflow tasks."""
        return self._write(qid, output_parameters, None)

    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]:
        """Write mapped values and record, per key, what each write replaced.

        The previous value is read under the same file lock as the write, so
        ``rollback`` can undo exactly this apply's keys later without holding
        the lock in between.
        """
        return self._write(qid, output_parameters, record)

    def _write(
        self,
        qid: str,
        output_parameters: dict[str, Any],
        record: ParamsApplyRecord | None,
    ) -> set[str]:
        updated_files: set[str] = set()
        params_dir = self._resolve_params_dir()
        if params_dir is None:
            return updated_files

        label = self._resolve_qubit_label(qid)
        if label is None:
            return updated_files

        for key, param in output_parameters.items():
            value = self._extract_value(param)
            if value is None:
                continue
            for file_name in sorted(self._resolve_file_names({key: param})):
                if self._update_yaml(
                    params_dir / file_name,
                    self._yaml_key(file_name, label),
                    self._yaml_value(file_name, value),
                    unit=self._yaml_unit(file_name, param),
                    param_unit=self._param_unit(param),
                    record=record,
                ):
                    updated_files.add(file_name)

        return updated_files

    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        """Read back every mapped YAML value and return verified file names."""
        params_dir = self._resolve_params_dir()
        if params_dir is None:
            raise ValueError("Qubex params directory is not available")
        label = self._resolve_qubit_label(qid)
        if label is None:
            raise ValueError(f"Could not resolve Qubex label for qid={qid}")

        verified: set[str] = set()
        for key, param in output_parameters.items():
            expected = self._extract_value(param)
            if expected is None:
                raise ValueError(f"Parameter '{key}' has no verifiable value")
            file_names: list[str] = []
            mapped = self._param_file_map.get(key)
            if mapped is not None:
                file_names.append(mapped)
            file_names.extend(self._extra_file_map.get(key, []))
            if not file_names:
                raise ValueError(f"Parameter '{key}' has no params YAML mapping")

            for file_name in file_names:
                file_path = params_dir / file_name
                if not file_path.exists():
                    raise ValueError(f"Mapped params file does not exist: {file_name}")
                lock_path = file_path.with_suffix(file_path.suffix + ".lock")
                lock_path.touch(exist_ok=True)
                with self._file_lock(lock_path), file_path.open("r") as fp:
                    data = self._yaml.load(fp) or {}
                section = data.get("data") if isinstance(data, dict) else None
                yaml_key = self._yaml_key(file_name, label)
                actual = section.get(yaml_key) if isinstance(section, dict) else None
                expected_yaml = self._converted_value(
                    file_name, expected, self._param_unit(param), self._file_unit(data)
                )
                if not self._values_equal(actual, expected_yaml):
                    raise ValueError(
                        f"Backend verification failed for {file_name}:{yaml_key}: "
                        f"expected {expected_yaml!r}, got {actual!r}"
                    )
                verified.add(file_name)
        return verified

    def restore(self, snapshot: dict[str, bytes | None]) -> None:
        """Restore original files and remove files created during the update."""
        params_dir = self._resolve_params_dir()
        if params_dir is None:
            raise ValueError("Qubex params directory is not available")

        for file_name, content in snapshot.items():
            file_path = params_dir / file_name
            lock_path = file_path.with_suffix(file_path.suffix + ".lock")
            lock_path.touch(exist_ok=True)
            with self._file_lock(lock_path):
                if content is None:
                    file_path.unlink(missing_ok=True)
                    continue
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=params_dir,
                    suffix=".tmp",
                    delete=False,
                ) as tmp_fp:
                    tmp_path = Path(tmp_fp.name)
                    tmp_fp.write(content)
                try:
                    os.replace(tmp_path, file_path)
                finally:
                    with contextlib.suppress(FileNotFoundError):
                        tmp_path.unlink()

    def rollback(self, record: ParamsApplyRecord) -> ParamsRollbackResult:
        """Undo the keys an apply wrote, keeping changes made after it.

        Under each file's lock, a key is restored only while it still holds the
        value the apply wrote. A key another writer changed since is left in
        place and reported as a conflict. A ``meta.unit`` the apply added is
        removed only when the data section is back to its state before the
        apply, and a file the apply created is removed only when nothing else
        remains in it.
        """
        params_dir = self._resolve_params_dir()
        if params_dir is None:
            raise ValueError("Qubex params directory is not available")

        restored: list[str] = []
        removed: list[str] = []
        conflicts: list[str] = []
        for file_name, undo in sorted(record.files.items()):
            file_path = params_dir / file_name
            lock_path = file_path.with_suffix(file_path.suffix + ".lock")
            lock_path.touch(exist_ok=True)
            with self._file_lock(lock_path):
                try:
                    with file_path.open("r") as fp:
                        data = self._yaml.load(fp)
                except FileNotFoundError:
                    conflicts.append(f"{file_name}: removed after the apply wrote it")
                    continue
                section = data.get("data") if isinstance(data, dict) else None
                if not isinstance(section, dict):
                    conflicts.append(f"{file_name}: data section replaced after the apply")
                    continue

                changed = False
                for key, change in undo.fields.items():
                    current = section.get(key)
                    if key not in section or current != change.written:
                        conflicts.append(
                            f"{file_name}:{key} changed after the apply "
                            f"(wrote {change.written!r}, now {current!r}); left in place"
                        )
                        continue
                    if change.had_value:
                        section[key] = change.previous
                    else:
                        del section[key]
                    restored.append(f"{file_name}:{key}")
                    changed = True

                if undo.added_unit is not None:
                    meta = data.get("meta")
                    if isinstance(meta, dict) and meta.get("unit") == undo.added_unit:
                        if dict(section) == undo.previous_data:
                            del meta["unit"]
                            if not meta:
                                del data["meta"]
                            changed = True
                        else:
                            conflicts.append(
                                f"{file_name}: meta.unit {undo.added_unit!r} kept because "
                                "the data changed after the apply"
                            )

                if not undo.existed and not section and set(data) <= {"data"}:
                    file_path.unlink(missing_ok=True)
                    removed.append(file_name)
                    continue
                if changed:
                    self._atomic_dump(file_path, data)
        return ParamsRollbackResult(
            restored=tuple(restored),
            removed_files=tuple(removed),
            conflicts=tuple(conflicts),
        )

    def _atomic_dump(self, file_path: Path, data: Any) -> None:
        with contextlib.ExitStack() as cleanup:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=file_path.parent,
                suffix=".tmp",
                delete=False,
            ) as tmp_fp:
                tmp_path = Path(tmp_fp.name)
                cleanup.callback(tmp_path.unlink, missing_ok=True)
                self._yaml.dump(data, tmp_fp)
            os.replace(tmp_path, file_path)

    def _resolve_file_names(self, output_parameters: dict[str, Any]) -> set[str]:
        file_names: set[str] = set()
        for parameter_name in output_parameters:
            mapped = self._param_file_map.get(parameter_name)
            if mapped is not None:
                file_names.add(mapped)
            file_names.update(self._extra_file_map.get(parameter_name, []))
        return file_names

    @staticmethod
    def _extract_value(param: Any) -> float | int | str | None:
        if isinstance(param, ParameterModel):
            return YamlParamsUpdater._coerce_value(param.value)

        if isinstance(param, dict) and "value" in param:
            return YamlParamsUpdater._coerce_value(param.get("value"))

        value = getattr(param, "value", param)
        return YamlParamsUpdater._coerce_value(value)

    def _yaml_unit(self, file_name: str, param: Any) -> str | None:
        """Return the unit to declare in a MUX file that lacks ``meta.unit``.

        Qubex rejects capture delay files without ``meta.unit``, and the task
        units (ndelay, word, ns) are the ones it accepts. Other files are left
        alone: Qubex converts their values by ``meta.unit``.
        """
        if file_name not in self._mux_file_names:
            return None
        return self._param_unit(param)

    @staticmethod
    def _param_unit(param: Any) -> str | None:
        if isinstance(param, ParameterModel):
            unit: Any = param.unit
        elif isinstance(param, dict):
            unit = param.get("unit")
        else:
            unit = getattr(param, "unit", None)
        return unit if isinstance(unit, str) and unit.strip() else None

    @staticmethod
    def _file_unit(data: Any) -> str | None:
        meta = data.get("meta") if isinstance(data, dict) else None
        unit = meta.get("unit") if isinstance(meta, dict) else None
        return str(unit) if unit else None

    def _converted_value(
        self,
        file_name: str,
        value: float | int | str,
        param_unit: str | None,
        file_unit: str | None,
    ) -> float | int | str:
        """Return the value as written to ``file_name``.

        MUX files keep the task unit and declare it in ``meta.unit`` instead.
        """
        if file_name in self._mux_file_names:
            return value
        return convert_param_value_for_yaml(value, param_unit, file_unit)

    @staticmethod
    def _coerce_value(value: Any) -> float | int | str | None:
        if value is None:
            return None

        if hasattr(value, "item"):
            with contextlib.suppress(Exception):
                value = value.item()

        # bool is an int subclass; never write True as 1.0 into a params file.
        if isinstance(value, bool):
            return None

        if isinstance(value, (int, float)):
            numeric = float(value)
            if not math.isfinite(numeric):
                return None
            return numeric

        if isinstance(value, str):
            return value
        return None

    def _yaml_key(self, file_name: str, label: str) -> str | int:
        """Return the data key: the qubit label, or the MUX index for MUX files."""
        if file_name not in self._mux_file_names:
            return label
        index = self._label_index(label)
        if index is None:
            raise ValueError(f"Cannot resolve the MUX of {label!r} for {file_name}")
        return index // QUBITS_PER_MUX

    def _yaml_value(self, file_name: str, value: float | int | str) -> float | int | str:
        """Keep integral MUX settings as integers, as Qubex validates them."""
        if file_name in self._mux_file_names and isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    def _update_yaml(
        self,
        file_path: Path,
        qubit_label: str | int,
        value: float | int | str,
        *,
        unit: str | None = None,
        param_unit: str | None = None,
        record: ParamsApplyRecord | None = None,
    ) -> bool:
        """Create or update a mapped YAML file under a lock with an atomic write.

        A file without ``meta.unit`` gets ``unit`` when one is given. The value
        is converted from ``param_unit`` to the unit the file is read in. With a
        ``record``, the replaced value is recorded after the write lands.
        """
        lock_path = file_path.with_suffix(file_path.suffix + ".lock")
        lock_path.touch(exist_ok=True)

        with self._file_lock(lock_path):
            # Read current data under lock
            existed = True
            try:
                with file_path.open("r") as fp:
                    data = self._yaml.load(fp) or CommentedMap()
            except FileNotFoundError:
                existed = False
                data = CommentedMap()

            if not isinstance(data, CommentedMap):
                data = CommentedMap(data)

            section = data.get("data")
            if section is None or not isinstance(section, dict):
                section = CommentedMap()
                data["data"] = section
            elif not isinstance(section, CommentedMap):
                section = CommentedMap(section)
                data["data"] = section

            meta = data.get("meta")
            existing_unit = meta.get("unit") if isinstance(meta, dict) else None
            value = self._converted_value(file_path.name, value, param_unit, self._file_unit(data))
            if unit is not None and unit != "" and existing_unit and str(existing_unit) != unit:
                raise ValueError(
                    f"{file_path.name} declares meta.unit={existing_unit!r}, "
                    f"but the parameter uses {unit!r}"
                )
            missing_unit = bool(unit) and not existing_unit
            current_value = section.get(qubit_label)
            needs_scalar_rewrite = file_path.name in self._mux_file_names and type(
                current_value
            ) is not type(value)
            if (
                self._values_equal(current_value, value)
                and not missing_unit
                and not needs_scalar_rewrite
            ):
                return False

            previous_data = dict(section)
            had_value = qubit_label in section
            if missing_unit:
                if not isinstance(meta, dict):
                    meta = CommentedMap()
                    data.insert(0, "meta", meta)
                meta["unit"] = unit

            self._set_ordered(section, qubit_label, value)

            self._atomic_dump(file_path, data)
            if record is not None:
                undo = record.files.get(file_path.name)
                if undo is None:
                    undo = _FileUndo(existed=existed, previous_data=previous_data)
                    record.files[file_path.name] = undo
                if missing_unit and undo.added_unit is None:
                    undo.added_unit = unit
                # A unit-only write leaves the value as it was, so it has no key to undo.
                value_changed = needs_scalar_rewrite or not self._values_equal(current_value, value)
                prior = undo.fields.get(qubit_label)
                if prior is not None:
                    prior.written = value
                elif value_changed:
                    undo.fields[qubit_label] = _FieldUndo(
                        had_value=had_value, previous=current_value, written=value
                    )

        lock_path.touch(exist_ok=True)
        return True

    @staticmethod
    def _values_equal(current: Any, new: Any) -> bool:
        if current is None and new is None:
            return True
        if isinstance(current, (int, float)) and isinstance(new, (int, float)):
            return abs(float(current) - float(new)) <= 1e-9
        return bool(current == new)

    @staticmethod
    def _label_index(label: str) -> int | None:
        if len(label) < 3 or label[0] not in {"Q", "q"}:
            return None
        try:
            return int(label[1:])
        except ValueError:
            return None

    def _set_ordered(
        self, section: CommentedMap, label: str | int, value: float | int | str
    ) -> None:
        if label in section:
            section[label] = value
            return

        label_index = label if isinstance(label, int) else self._label_index(label)
        if label_index is None:
            section[label] = value
            return

        insert_pos = None
        for idx, existing in enumerate(section):
            existing_index = (
                existing if isinstance(existing, int) else self._label_index(str(existing))
            )
            if existing_index is None:
                continue
            if label_index < existing_index:
                insert_pos = idx
                break

        if insert_pos is None:
            section[label] = value
        else:
            section.insert(insert_pos, label, value)
