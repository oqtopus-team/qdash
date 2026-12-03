"""Run pages and selections, chat call keys, and the planner and evaluator models of a run."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from qdash.agent.config import load_agent_config
from qdash.api.services.pi_chat_service import thinking_level

if TYPE_CHECKING:
    from qdash.api.schemas.evaluation import EvaluationRunSummary
    from qdash.dbmodel.evaluation import EvaluationDocument
    from qdash.dbmodel.evaluation_run import EvaluationRunDocument

EvaluationRecord = Mapping[str, Any]
"""One record the runtime's `/evaluate` route returns.

Its JSON shape is owned by the runtime and read defensively, field by field.
"""


def planner_model_config() -> tuple[dict[str, str], str | None]:
    """The chat planner the UI would use, as the runtime wants it, with its thinking level."""
    config = load_agent_config()
    model = config.chat_models[0] if config.chat_models else config.model
    return (
        {"provider": model.provider, "name": model.name},
        thinking_level(config.model_copy(update={"model": model})),
    )


def evaluation_model_config(requested: dict[str, str] | None) -> dict[str, str] | None:
    """Resolve a requested evaluator against the configured evaluation model list."""
    candidates = load_agent_config().evaluation_models
    if not candidates:
        if requested is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="no evaluation models are configured",
            )
        return None
    if requested is None:
        default = candidates[0]
        return {"provider": default.provider, "name": default.name}
    selected = next(
        (
            candidate
            for candidate in candidates
            if candidate.provider == requested.get("provider")
            and candidate.name == requested.get("name")
        ),
        None,
    )
    if selected is None:
        identity = f"{requested.get('provider', '')}/{requested.get('name', '')}"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"evaluation model {identity} is not configured",
        )
    return {"provider": selected.provider, "name": selected.name}


def model_from_identity(identity: str | None) -> dict[str, str] | None:
    """Parse a stored `provider/modelId`, preserving slashes in the model id."""
    if identity is None or identity == "" or "/" not in identity:
        return None
    provider, name = identity.split("/", 1)
    return {"provider": provider, "name": name}


@dataclass
class RunsPage:
    """One page of runs, newest first."""

    runs: list[EvaluationRunSummary]
    has_more: bool
    total: int


@dataclass
class RunSelection:
    """A created run, its queued evaluations, and why entities were left out."""

    run: EvaluationRunDocument
    evaluations: list[EvaluationDocument]
    skipped: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ChatCallKey:
    """One evaluation tool call of one chat turn, as every stream of the turn names it.

    `call` names the call within the turn: the durable entry of its result in the
    runtime's transcript, which every stream of the turn reports the same way
    whatever ID the model gave the call.
    """

    session_id: str
    request_id: str
    call: str

    def ids(self, project_id: str, username: str) -> tuple[str, str]:
        """The run and evaluation IDs of this call in the project's ledger."""
        material = json.dumps(
            [project_id, username, self.session_id, self.request_id, self.call],
            separators=(",", ":"),
        )
        digest = hashlib.sha256(material.encode()).hexdigest()[:32]
        return f"evr_{digest}", f"ev_{digest}"


class ChatTurnRefusedError(Exception):
    """A request of a chat turn came from another project than the turn's own."""

    detail = "This message was sent in another project; open the chat in that project."
