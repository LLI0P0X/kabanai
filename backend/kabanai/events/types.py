"""Typed events: name -> owning module + payload shape (docs/02, docs/03, docs/09).

Modules publish typed events; the bus validates every payload against the model
registered here before the row is written, so an event feed consumer can rely on
the shape. Owners are declared here too, which is what keeps a module from
emitting another module's event types.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, StrictBool, StrictInt, StrictStr

EVENT_OWNERS: dict[str, str] = {}
EVENT_PAYLOADS: dict[str, Any] = {}


class _WorkspaceCreated(BaseModel):
    name: StrictStr


class _ProjectCreated(BaseModel):
    name: StrictStr
    prefix: StrictStr


class _ProjectSettingsUpdated(BaseModel):
    keys: list[StrictStr]


class _ActorRegistered(BaseModel):
    kind: StrictStr
    name: StrictStr


class _ActorPasswordSet(BaseModel):
    """The password write's feed copy (docs/08 Auth, KBN-96): the actor whose
    `humans.auth_hash` changed. The payload carries the id and nothing else —
    never the hash, never the plaintext: an event row is the feed copy of a
    fact, and the fact here is that a password was set, not what it was."""

    actor_id: StrictStr


class _AgentStatusChanged(BaseModel):
    name: StrictStr
    from_status: StrictStr
    to_status: StrictStr


class _MemberJoined(BaseModel):
    actor_id: StrictStr
    role: StrictStr
    level: StrictInt | None = None
    domains: list[StrictStr] = []


class _TokenIssued(BaseModel):
    actor_id: StrictStr
    scopes: list[StrictStr] = []
    expires_at: StrictStr | None = None


class _TokenRevokedPayload(BaseModel):
    actor_id: StrictStr


class _CardCreated(BaseModel):
    key: StrictStr
    number: StrictInt
    stage: StrictStr
    min_level: StrictInt
    priority: StrictInt
    domain: StrictStr


class _CardUpdated(BaseModel):
    fields: list[StrictStr] = []


class _CardMoved(BaseModel):
    from_stage: StrictStr
    to_stage: StrictStr
    reason: StrictStr


class _CardFlagged(BaseModel):
    set: Mapping[str, Any] = {}
    clear: list[StrictStr] = []


class _CardEscalated(BaseModel):
    from_level: StrictInt
    to_level: StrictInt
    failures: StrictInt


class _CardLinked(BaseModel):
    type: StrictStr
    to_card: StrictStr


class _CardUnlinked(BaseModel):
    """The undo of `_CardLinked` (docs/03: a link is a row, deleting it writes this).

    `reason` is what the caller was asked for (docs/06's `unlink_card` signature); it is
    optional because the shape has to fit an undo a human did on their own, where nothing
    but the delete was demanded.
    """

    type: StrictStr
    to_card: StrictStr
    reason: StrictStr | None = None


class _CommentAdded(BaseModel):
    text: StrictStr


class _AttemptStarted(BaseModel):
    stage_from: StrictStr
    min_level: StrictInt
    lease_expires_at: StrictStr


class _AttemptCompleted(BaseModel):
    outcome: StrictStr
    card_stage: StrictStr | None = None


class _AttemptDebriefed(BaseModel):
    failure_class: StrictStr
    summary: StrictStr
    auto: StrictBool = False


class _AttemptExpired(BaseModel):
    lease_expires_at: StrictStr
    auto: StrictBool = True


class _AttemptReleased(BaseModel):
    reason: StrictStr


class _LeaseTouched(BaseModel):
    lease_expires_at: StrictStr


class _BranchLinked(BaseModel):
    branch: StrictStr
    base: StrictStr


class _BranchReported(BaseModel):
    branch: StrictStr
    state: StrictStr
    head_sha: StrictStr | None = None


class _ReviewDone(BaseModel):
    attempt_id: StrictStr
    verdict: StrictStr
    items: list[Mapping[str, Any]] = []


class _SkillAdded(BaseModel):
    name: StrictStr
    version: StrictInt


class _SkillUpdated(BaseModel):
    """The content update a skill write produced (docs/03 names the `skill.*`
    family; the member joined the registry with the skills module, KBN-87).

    The same shape as `_SkillAdded`: the fact a write lands is the version the
    row now holds.
    """

    name: StrictStr
    version: StrictInt


class _JobQueued(BaseModel):
    lang: StrictStr
    src_hash: StrictStr


class _JobClaimed(BaseModel):
    lang: StrictStr
    src_hash: StrictStr


class _JobDone(BaseModel):
    lang: StrictStr
    src_hash: StrictStr


class _JobFailed(BaseModel):
    lang: StrictStr
    error: StrictStr
    attempts: StrictInt


_REGISTRATION: tuple[tuple[str, str, Any], ...] = (
    ("workspace.created", "projects", _WorkspaceCreated),
    ("project.created", "projects", _ProjectCreated),
    ("project.settings_updated", "projects", _ProjectSettingsUpdated),
    ("actor.registered", "actors", _ActorRegistered),
    ("actor.password_set", "actors", _ActorPasswordSet),
    ("agent.status_changed", "actors", _AgentStatusChanged),
    ("member.joined", "actors", _MemberJoined),
    ("token.issued", "actors", _TokenIssued),
    ("token.revoked", "actors", _TokenRevokedPayload),
    ("card.created", "cards", _CardCreated),
    ("card.updated", "cards", _CardUpdated),
    ("card.moved", "cards", _CardMoved),
    ("card.flagged", "cards", _CardFlagged),
    ("card.escalated", "cards", _CardEscalated),
    ("card.linked", "cards", _CardLinked),
    ("card.unlinked", "cards", _CardUnlinked),
    ("comment.added", "cards", _CommentAdded),
    ("attempt.started", "attempts", _AttemptStarted),
    ("attempt.completed", "attempts", _AttemptCompleted),
    ("attempt.debriefed", "attempts", _AttemptDebriefed),
    ("attempt.expired", "attempts", _AttemptExpired),
    ("attempt.released", "attempts", _AttemptReleased),
    ("lease.touched", "attempts", _LeaseTouched),
    ("branch.linked", "gitops", _BranchLinked),
    ("branch.reported", "gitops", _BranchReported),
    ("review.done", "reviews", _ReviewDone),
    ("skill.added", "skills", _SkillAdded),
    ("skill.updated", "skills", _SkillUpdated),
    ("job.queued", "jobs", _JobQueued),
    ("job.claimed", "jobs", _JobClaimed),
    ("job.done", "jobs", _JobDone),
    ("job.failed", "jobs", _JobFailed),
)

for _name, _owner, _payload in _REGISTRATION:
    EVENT_OWNERS[_name] = _owner
    EVENT_PAYLOADS[_name] = _payload
