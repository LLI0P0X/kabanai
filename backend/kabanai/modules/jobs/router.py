"""Thin REST transport for the `jobs` module (docs/06-jobs, docs/09 boundary).

The job-services REST contract — "not MCP", "not board routes": the three
served routes of docs/06, answered under `jobs:*`-scoped tokens. The door holds
no rule: it presents the bearer, opens the one transaction the service call
runs in, and lets a refusal propagate to the app's 403 renderer unchanged
(docs/06, Two doors one service layer — the rule describes the board routes,
and these are not board routes).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header
from pydantic import BaseModel, ConfigDict

from ...core.db import transaction
from ...core.tokens import bearer_presentation
from .service import authorize, claim, post_fail, post_result

router = APIRouter(tags=["jobs"])


class TranslationResultAsk(BaseModel):
    """The result body docs/06 names: `{title, description}`."""

    model_config = ConfigDict(extra="forbid")

    title: str
    description: str


class TranslationFailAsk(BaseModel):
    """The fail body docs/06 names: `{error}`."""

    model_config = ConfigDict(extra="forbid")

    error: str


@router.post("/jobs/translations/claim")
async def claim_translation(authorization: str = Header(...)) -> dict[str, Any]:
    """POST /jobs/translations/claim — the queue's claim (docs/06-jobs).

    The answer is the contract's `{job: {...}}`; an empty queue answers
    `NO_JOB` through the app's refusal renderer, the sibling of `NO_TASK`.
    """

    async with transaction() as conn:
        actor, project_ids = await authorize(
            conn, presentation=bearer_presentation(authorization)
        )
        return await claim(conn, project_ids=project_ids, actor_id=actor.id)


@router.post("/jobs/translations/{job_id}/result")
async def post_translation_result(
    job_id: str,
    ask: TranslationResultAsk,
    authorization: str = Header(...),
) -> dict[str, Any]:
    """POST /jobs/translations/{id}/result — the translation lands (docs/06-jobs).

    Validated against the card's own caps and stored into `cards.i18n` under
    the job's `src_hash` through the cards module's service; the job's row
    lands `done` in the same transaction.
    """

    async with transaction() as conn:
        actor, project_ids = await authorize(
            conn, presentation=bearer_presentation(authorization)
        )
        return await post_result(
            conn,
            job_id=job_id,
            actor=actor,
            project_ids=project_ids,
            title=ask.title,
            description=ask.description,
        )


@router.post("/jobs/translations/{job_id}/fail")
async def post_translation_fail(
    job_id: str,
    ask: TranslationFailAsk,
    authorization: str = Header(...),
) -> dict[str, Any]:
    """POST /jobs/translations/{id}/fail — the attempt is charged (docs/06-jobs).

    The job re-queues until `translation.max_attempts`, then lands `failed`
    with the error; the charge is audited by the `job.failed` row either way.
    """

    async with transaction() as conn:
        actor, project_ids = await authorize(
            conn, presentation=bearer_presentation(authorization)
        )
        return await post_fail(
            conn,
            job_id=job_id,
            actor=actor,
            project_ids=project_ids,
            error=ask.error,
        )
