# Calibration Provenance

Provenance links tasks to published parameter versions. Task history keeps measurements and
effective inputs; provenance versions values published to the calibration database.

## Model the Lineage Graph

| Record / relation | Meaning |
| --- | --- |
| Entity | One published parameter version for a target |
| Activity | The task, manual edit, or seed import that produced it |
| `used` | Activity → input version |
| `wasGeneratedBy` | Output version → activity |
| `wasDerivedFrom` | Output version → input version |

<Diagram name="provenance-lineage" caption="A task links published outputs to recorded input entities." />

Use the model's ID generators for entities and activities; all writers must share their format.

## Record Published Values

The task recorder saves history first, then records provenance when enabled. It resolves current
input entities, creates versions only for successfully written output destinations, and links
them to the activity and inputs. New versions close the previous current version; a unique index
protects version numbers.

Input lookup uses parameter name and target without comparing the effective value. An override
can therefore differ from the linked entity; use task history to inspect actual inputs.

Measurement-only output creates no current provenance entity. Recording failures are logged
without turning a successful measurement into a failure, so a missing edge is not proof that
the task never ran. Manual edits and seed imports have their own recording paths.

## Query the Graph

`ProvenanceService` scopes reads to the active project. It supports parameter history, upstream
lineage, downstream impact, comparisons, and change summaries. The UI follows entity IDs, not
inferred task-name relationships. See [OpenAPI](../../reference/openapi.md) for route contracts.

<Diagram name="provenance-architecture" caption="Workflow tasks, manual edits, and seed imports write the provenance graph; ProvenanceService queries it for the UI." />

## Extend Provenance Recording

Create an activity and versions only after calibration updates succeed. Preserve project, chip, target,
execution, and task identity throughout the graph. Do not treat current input links as proof
that the linked value was used; exact lineage would also require effective-value matching.

## Implementation Files

| File | Responsibility |
| --- | --- |
| `src/qdash/dbmodel/provenance.py` | Documents and stable IDs |
| `src/qdash/repository/provenance/` | Version writes (`parameter_version.py`), relations and traversal (`relation.py`), activities (`activity.py`) |
| `src/qdash/workflow/engine/task/provenance_recorder.py` | Task recording |

Run `uv run pytest tests/qdash/workflow/engine/task/test_provenance_recorder.py` for recorder
changes, and repository/API provenance tests for traversal or scope changes.
