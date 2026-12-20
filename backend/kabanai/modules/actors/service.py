"""Rules for actors, memberships and tokens (docs/05, docs/09-security).

Auth lives here, not in the transports: a REST route and an MCP tool both call
`authenticate`, so level / role / scope checks cannot be skipped by one
transport. Services take ids; transports resolve names and card keys.

Two decisions this file makes visible, both mirrored into the docs:

* Registration is recorded under a project (`events.project_id` is NOT NOT-NULL
  in docs/03 — docs/03 amendment says an actor event carries the project the
  actor was registered into, so registration requires that context).
* `api_tokens.project_scopes` holds the vocabulary `project:<id>` /
  `jobs:<kind>`; docs/03 names only project ids, docs/06 adds `jobs:*` tokens,
  and one column serves both (docs/03 + docs/06 amendments).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from ...core.config import resolve_system_settings
from ...core.dtime import expired, now_text, plus_minutes
from ...core.errors import (
    CONFLICT,
    ROLE_REQUIRED,
    SCOPE_DENIED,
    UNKNOWN_ACTOR,
    UNKNOWN_TOKEN,
    reject,
)
from ...core.tokens import (
    JOBS_SCOPE,
    PROJECT_SCOPE,
    new_raw_token,
    project_scope,
    project_scopes_of,
    scope_named,
)
from ...events.bus import publish
from ..attempts.repo import live_for
from .events import MODULE
from .models import (
    ACTOR_KINDS,
    AGENT_STATUSES,
    MEMBER_ROLES,
    ActorRow,
    AgentRow,
    HumanRow,
    MemberRow,
    TokenRow,
)
from .repo import (
    find_actor,
    find_agent,
    find_member,
    find_token,
    insert_actor,
    insert_agent,
    insert_human,
    insert_member,
    insert_token,
    list_members,
    revoke_token,
    touch_agent,
)


async def actor(conn, ref: str) -> ActorRow:
    found = await find_actor(conn, ref)
    if found is None:
        raise reject(UNKNOWN_ACTOR, f"no actor {ref}")
    return found


async def register(conn, *, kind: str, name: str, project_id: str) -> ActorRow:
    """Names are unique (docs/03); a duplicate is a CONFLICT, never a merge."""

    if kind not in ACTOR_KINDS:
        raise reject(UNKNOWN_ACTOR, f"actor kind must be one of human, agent; got {kind}")
    taken = await find_actor(conn, name)
    if taken is not None:
        raise reject(CONFLICT, f"actor name {name} is already registered")
    row = await insert_actor(conn, kind=kind, name=name)
    await publish(
        conn,
        module=MODULE,
        type="actor.registered",
        project_id=project_id,
        actor_id=row.id,
        payload={"kind": kind, "name": name},
    )
    return row


async def add_human(
    conn,
    *,
    project_id: str,
    name: str,
    email: str | None = None,
    default_lang: str,
    role: str = "owner",
) -> tuple[HumanRow, MemberRow]:
    """A human is an actor + a `humans` row + a membership (docs/03 graph)."""

    if role not in MEMBER_ROLES:
        raise reject(ROLE_REQUIRED, f"role must be one of {sorted(MEMBER_ROLES)}")
    actor_row = await register(conn, kind="human", name=name, project_id=project_id)
    human = await insert_human(conn, actor_id=actor_row.id, email=email, default_lang=default_lang)
    member = await insert_member(
        conn,
        project_id=project_id,
        actor_id=actor_row.id,
        role=role,
        level=None,
        domains=[],
    )
    await publish(
        conn,
        module=MODULE,
        type="member.joined",
        project_id=project_id,
        actor_id=actor_row.id,
        payload={
            "actor_id": actor_row.id,
            "role": role,
            "level": None,
            "domains": [],
        },
    )
    return human, member


async def add_agent(
    conn,
    *,
    project_id: str,
    name: str,
    level: int,
    model: str | None = None,
    driver: str,
    config: dict,
    role: str = "member",
    domains: list[str] | None = None,
) -> tuple[AgentRow, MemberRow]:
    """An agent is an actor + an `agents` row + a membership (docs/05)."""

    if role not in MEMBER_ROLES:
        raise reject(ROLE_REQUIRED, f"role must be one of {sorted(MEMBER_ROLES)}")
    actor_row = await register(conn, kind="agent", name=name, project_id=project_id)
    agent = await insert_agent(
        conn,
        actor_id=actor_row.id,
        level=level,
        model=model,
        driver=driver,
        config=config,
    )
    member = await insert_member(
        conn,
        project_id=project_id,
        actor_id=actor_row.id,
        role=role,
        level=None,
        domains=domains or [],
    )
    await publish(
        conn,
        module=MODULE,
        type="member.joined",
        project_id=project_id,
        actor_id=actor_row.id,
        payload={
            "actor_id": actor_row.id,
            "role": role,
            "level": None,
            "domains": domains or [],
        },
    )
    return agent, member


async def issue_token(
    conn,
    *,
    project_id: str,
    actor_ref: str,
    scopes: Sequence[str],
    expires_minutes: int | None = None,
) -> tuple[TokenRow, str]:
    """Mints a raw token; the raw value exists only in the returned pair.

    docs/05: token issuance is an owner power, and one token per agent is the
    norm — rotation means issuing a new one and revoking the old.

    docs/06 amendment: issuing implies `project:<project_id>`, so minting needs no
    scope flag to act in the issuing project. A listed scope must carry the
    `project:` / `jobs:` vocabulary and name something, so a typo fails at minting
    time instead of becoming a scope no call can ever satisfy.
    """

    actor_row = await actor(conn, actor_ref)
    # Issuing always carries the issuing project (docs/06 amendment: `token issue
    # --project X` needs no `--scope` to act in X; an extra scope must name something).
    listed = [project_scope(project_id)]
    for scope in scopes:
        if not scope_named(scope):
            raise reject(
                SCOPE_DENIED,
                f"`{scope}` names nothing",
                legal=[f"{PROJECT_SCOPE}<project_id>", f"{JOBS_SCOPE}<kind>"],
            )
        if scope not in listed:
            listed.append(scope)
    expires_at = plus_minutes(now_text(), expires_minutes) if expires_minutes else None
    presentation = new_raw_token()
    row = await insert_token(
        conn,
        actor_id=actor_row.id,
        presentation=presentation,
        scopes=list(listed),
        expires_at=expires_at,
    )
    await publish(
        conn,
        module=MODULE,
        type="token.issued",
        project_id=project_id,
        actor_id=actor_row.id,
        payload={"actor_id": actor_row.id, "scopes": list(listed), "expires_at": expires_at},
    )
    return row, presentation


async def revoke(conn, *, project_id: str, presentation: str, actor_ref: str) -> TokenRow:
    """Revoking is the other half of token rotation (docs/09-security)."""

    actor_row = await actor(conn, actor_ref)
    token = await find_token(conn, presentation)
    if token is None:
        raise reject(UNKNOWN_TOKEN, "no such token")
    if token.actor_id != actor_row.id:
        raise reject(CONFLICT, f"token {token.id} belongs to another actor")
    await revoke_token(conn, token.id)
    await publish(
        conn,
        module=MODULE,
        type="token.revoked",
        project_id=project_id,
        actor_id=actor_row.id,
        payload={"actor_id": actor_row.id},
    )
    return token


async def authenticate(
    conn,
    *,
    presentation: str,
    project_id: str | None = None,
    roles: set[str] | None = None,
) -> ActorRow:
    """Token -> actor, with scope and role checks (docs/06, docs/09-security)."""

    token = await find_token(conn, presentation)
    if token is None:
        raise reject(UNKNOWN_TOKEN, "no such token")
    if token.revoked_at is not None:
        raise reject(UNKNOWN_TOKEN, f"token {token.id} was revoked")
    if token.expires_at is not None and expired(token.expires_at):
        raise reject(UNKNOWN_TOKEN, f"token {token.id} expired at {token.expires_at}")
    actor_row = await find_actor(conn, token.actor_id)
    if actor_row is None:
        raise reject(UNKNOWN_ACTOR, f"token {token.id} has no actor")
    scopes = json.loads(token.project_scopes)
    if project_id is not None and project_scope(project_id) not in scopes:
        raise reject(
            SCOPE_DENIED,
            f"token is scoped to {project_scopes_of(scopes)}; "
            f"project {project_id} is not one of them",
            legal=project_scopes_of(scopes),
        )
    if roles is not None:
        if project_id is None:
            raise reject(ROLE_REQUIRED, "a role check needs the project the call acts on")
        member = await find_member(conn, project_id=project_id, actor_id=actor_row.id)
        if member is None or member.role not in roles:
            raise reject(
                ROLE_REQUIRED,
                f"{actor_row.name} needs one of roles {sorted(roles)} on this project",
                legal=sorted(roles),
            )
    return actor_row


async def present(
    conn,
    *,
    presentation: str,
    project_id: str | None = None,
) -> dict[str, object]:
    """The *presentation* of a bearer — one answer for both doors (docs/06 `whoami`).

    docs/09 names this concept under `core/tokens` and docs/06 warns against "two
    guesses", so REST's `GET /whoami` and the MCP `whoami` tool both call this: the
    actor's own row keys on top, then what the bearer reaches (its scope strings,
    the projects inside them with the role and level held there) and what it holds
    now (its live leases). `authenticate` runs first, so a bearer nobody can use
    never gets presented at all.
    """

    who = await authenticate(conn, presentation=presentation, project_id=project_id)
    token = await find_token(conn, presentation)
    if token is None:
        raise reject(UNKNOWN_TOKEN, "the presented bearer has no token row")
    scopes = json.loads(token.project_scopes)
    projects = [
        {
            "id": scope,
            "role": await role_of(conn, project_id=scope, actor_id=who.id),
            "level": await level_of(conn, project_id=scope, actor_id=who.id),
            "domains": await domains_of(conn, project_id=scope, actor_id=who.id),
        }
        for scope in project_scopes_of(scopes)
    ]
    leases = [
        {
            "attempt": row.id,
            "card_id": row.card_id,
            "lease_expires_at": row.lease_expires_at,
        }
        for row in await live_for(conn, actor_id=who.id)
    ]
    return {**who.model_dump(mode="json"), "scopes": scopes, "projects": projects, "leases": leases}


async def registry(conn, *, project_id: str) -> list[dict[str, Any]]:
    """The agents one project's board carries — docs/08's Registry.

    The row set is the project's agent members: actors carrying an `agents`
    row and a membership in the named project. The registry lists **agents**,
    not humans (docs/08's page is the Agents page; `level_of`'s "humans have
    none" is the same fact), so a human membership drops out at the `agents`
    row. Each row renders docs/08's fields from the real columns:

    * `status` — the closed set docs/03 declares (`idle|working|paused|
      offline`), rendered as it stands. This build's writers are measured:
      claim sets `working`, a close with no remaining live lease sets `idle`
      and the sweep `offline`; `paused` has no writer until M4's pause.
    * `level` — the effective level through `level_of`, the override read
      (`project_members.level` when set, else `agents.level`): the level the
      agent holds **in this project**, docs/05's override, rendered through
      the one function that states the rule rather than a second copy of it.
    * `model`, `last_seen_at` — the `agents` row's own columns.
    * `lease` — the agent's live leases, `attempts.repo.live_for` per agent:
      the existing per-actor read the capacity filter and `whoami` read, no
      second query path. The value is the list that read answers, in the
      entry shape whoami's `leases[]` names (`{attempt, card_id,
      lease_expires_at}`), empty when the agent holds none — an agent under a
      raised `max_concurrent_attempts` holds several, and the column drops
      none arbitrarily.

    Beside docs/08's five fields the row carries the agent's identity:
    `actor_id` — what the stats route addresses, so the page reads stats by
    the id the registry answered — and `name`, how the page says which agent.
    Rows answer in name order (the `find_actor` list precedent), stable
    across reads.
    """

    rows: list[dict[str, Any]] = []
    for member in await list_members(conn, project_id=project_id):
        agent = await find_agent(conn, member.actor_id)
        if agent is None:
            continue  # a human membership: the registry lists agents, not humans
        holder = await actor(conn, member.actor_id)
        leases = await live_for(conn, actor_id=member.actor_id)
        rows.append(
            {
                "actor_id": member.actor_id,
                "name": holder.name,
                "status": agent.status,
                "level": await level_of(
                    conn, project_id=project_id, actor_id=member.actor_id
                ),
                "model": agent.model,
                "last_seen_at": agent.last_seen_at,
                "lease": [
                    {
                        "attempt": row.id,
                        "card_id": row.card_id,
                        "lease_expires_at": row.lease_expires_at,
                    }
                    for row in leases
                ],
            }
        )
    rows.sort(key=lambda row: str(row["name"]))
    return rows


async def role_of(conn, *, project_id: str, actor_id: str) -> str | None:
    member = await find_member(conn, project_id=project_id, actor_id=actor_id)
    return None if member is None else member.role


async def level_of(conn, *, project_id: str, actor_id: str) -> int | None:
    """`project_members.level` overrides `agents.level` (docs/05); humans have none."""

    member = await find_member(conn, project_id=project_id, actor_id=actor_id)
    if member is not None and member.level is not None:
        return member.level
    agent = await find_agent(conn, actor_id)
    return None if agent is None else agent.level


async def domains_of(conn, *, project_id: str, actor_id: str) -> list[str]:
    """`[]` means every domain (docs/03)."""

    member = await find_member(conn, project_id=project_id, actor_id=actor_id)
    if member is None:
        return []
    return json.loads(member.domains)


async def max_concurrent_of(conn, *, actor_id: str) -> int | None:
    """An **agent's** live-lease cap, or `None` for an actor that has no worker-side cap.

    docs/05-pickup writes the filter for an agent ("fewer live leases than its effective
    `max_concurrent_attempts`") and docs/09 classes the key as **worker-side**: it is the
    number a runner obeys, and one session per attempt is the design's whole point. A human
    is not a runner — the escalation layer the humans are is expected to hold several cards
    at once, so `None` here means the question does not arise for them rather than that
    some default applies. Where an agent is concerned, the per-agent `agents.config`
    override wins over the `worker.max_concurrent_attempts` system default (docs/05-config);
    the control plane that **writes** that override is M2, so until then the default is the
    effective cap for every agent.
    """

    agent = await find_agent(conn, actor_id)
    if agent is None:
        return None
    configured = json.loads(agent.config).get("max_concurrent_attempts")
    if isinstance(configured, int):
        return configured
    return resolve_system_settings().worker.max_concurrent_attempts


async def set_status(conn, *, project_id: str, actor_id: str, status: str) -> AgentRow:
    """`agents.status` moves are audited; a no-op write is not an event."""

    if status not in AGENT_STATUSES:
        raise reject(CONFLICT, f"agent status must be one of {sorted(AGENT_STATUSES)}")
    agent = await find_agent(conn, actor_id)
    if agent is None:
        raise reject(UNKNOWN_ACTOR, "only agents carry a status")
    if agent.status == status:
        return agent
    holder = await find_actor(conn, actor_id)
    if holder is None:
        raise reject(UNKNOWN_ACTOR, f"actor {actor_id} has no row to audit")
    await touch_agent(conn, actor_id, status)
    await publish(
        conn,
        module=MODULE,
        type="agent.status_changed",
        project_id=project_id,
        actor_id=actor_id,
        payload={
            "name": holder.name,
            "from_status": agent.status,
            "to_status": status,
        },
    )
    return AgentRow.model_validate(
        {
            "actor_id": agent.actor_id,
            "level": agent.level,
            "model": agent.model,
            "driver": agent.driver,
            "config": agent.config,
            "status": status,
            "last_seen_at": agent.last_seen_at,
        }
    )
