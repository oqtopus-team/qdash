"""Reading notes returned with every agent session audit."""

from __future__ import annotations

AUDIT_NOTES = [
    (
        "Every event comes from a QDash record; nothing is inferred to fill a gap. A fact the "
        "records do not hold is listed in the event's `missing`."
    ),
    (
        "`agent_reported` text (intent, decisions, intervention summaries) is the agent's own "
        "statement; `server_record` and `server_computed` fields are QDash's. A decision's "
        "`evidence_snapshot` is what QDash's records said when the decision was recorded."
    ),
    (
        "`status_is_current` marks a status read live from a record that can still change "
        "(a running measurement, a commit, a backend apply, an evaluation, an intervention)."
    ),
    (
        "Candidate gate results are recomputed from the task result and the session's immutable "
        "policy. Figures and raw data are referenced by task_id; read them through the task-result "
        "API, which checks project access."
    ),
    (
        "A response is one snapshot of the records, read when its first page or the export was "
        "requested: two consecutive reads of every record agreed, so it is what the records held "
        "at one instant, provided no record changed and then changed back in between. Records "
        "written later are not in it; a new read includes them. Pages of one snapshot share its "
        "`snapshot_id`; a page is refused when the records changed since the first page."
    ),
    (
        "`model` is the provider and model the client host (pi CLI, the QDash web Agent, or "
        "another API client) reported for that record, read from its own runtime rather than from "
        "the agent's arguments. QDash records it as reported and does not verify it; a record "
        "without one lists `model` in `missing`. A model switch shows as a different `model` on "
        "later records and changes no scope or approval."
    ),
    (
        "Records are append-only through the QDash API. This is an application audit, not a "
        "tamper-proof ledger: a database administrator can change stored records."
    ),
]
