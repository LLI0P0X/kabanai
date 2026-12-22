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
    BAD_CREDENTIALS,
    CONFLICT,
    ILLEGAL_MOVE,
    MALFORMED_ARGUMENT,
    ROLE_REQUIRED,
    SCOPE_DENIED,
    UNKNOWN_ACTOR,
    UNKNOWN_CARD,
    UNKNOWN_TOKEN,
    reject,
)
from ...core.passwords import hash_password, verify_password
from ...core.session import verify_session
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
from ..cards.repo import find as find_card_row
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
    find_human,
    find_member,
    find_token,
    insert_actor,
    insert_agent,
    insert_human,
    insert_member,
    insert_token,
    list_members,
    live_tokens_for,
    revoke_token,
    touch_agent,
    update_auth_hash,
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
    await _role_check(conn, project_id=project_id, roles=roles, actor_row=actor_row)
    return actor_row


async def _role_check(
    conn,
    *,
    project_id: str | None,
    roles: set[str] | None,
    actor_row: ActorRow,
) -> None:
    """The role gate, one guard below every credential that reaches a door.

    Extracted from `authenticate` (KBN-96) so the session-cookie path runs the
    very same gate rather than a copy that could drift: a door that gates
    roles gates whoever authenticated it, bearer or cookie alike.
    """

    if roles is None:
        return
    if project_id is None:
        raise reject(ROLE_REQUIRED, "a role check needs the project the call acts on")
    member = await find_member(conn, project_id=project_id, actor_id=actor_row.id)
    if member is None or member.role not in roles:
        raise reject(
            ROLE_REQUIRED,
            f"{actor_row.name} needs one of roles {sorted(roles)} on this project",
            legal=sorted(roles),
        )


async def set_password(conn, *, project_id: str, actor_ref: str, password: str) -> HumanRow:
    """The password write (docs/08 Auth, KBN-96): hash before the write, one transaction.

    The humans table is the actors module's, so the write is this service's
    over `repo.update_auth_hash` — the verb hashes (`core/passwords.py`, the
    stdlib KDF under the named `auth.*` settings) and the row carries the hash
    only: the plaintext exists in the caller's ask and nowhere stored, at no
    point. The event is the feed copy of the fact (03-notes: every event row
    is project-scoped, the humans row global), and the row, the event and the
    commit are one transaction — the door's.
    """

    actor_row = await actor(conn, actor_ref)
    if actor_row.kind != "human":
        raise reject(
            UNKNOWN_ACTOR,
            f"{actor_row.name} is an agent; only humans carry a login password",
            details={"kind": actor_row.kind},
        )
    if not password:
        raise reject(
            MALFORMED_ARGUMENT,
            "the password is empty; a login needs a password to match",
            details={"field": "password"},
        )
    human = await find_human(conn, actor_row.id)
    if human is None:
        raise reject(UNKNOWN_ACTOR, f"{actor_row.name} is a human with no humans row")
    stored = hash_password(password)
    await update_auth_hash(conn, actor_id=actor_row.id, auth_hash=stored)
    await publish(
        conn,
        module=MODULE,
        type="actor.password_set",
        project_id=project_id,
        actor_id=actor_row.id,
        payload={"actor_id": actor_row.id},
    )
    return HumanRow.model_validate({**human.model_dump(), "auth_hash": stored})


async def login(conn, *, name: str, password: str) -> ActorRow:
    """The login door's credential check (docs/08 Auth, KBN-96).

    One code for every failure and no leak of which half failed: an unknown
    name, an agent name, a human with no password set and a wrong password all
    answer `BAD_CREDENTIALS` with the same message, because a refusal that
    said which half failed would be a user-existence oracle (the card's
    recorded reading). A success mints nothing here — the cookie is the door's
    answer, signed from the actor this returns; the check itself writes no row
    and publishes no event (a login changes no board fact).
    """

    message = "the name and password did not match any stored login"
    actor_row = await find_actor(conn, name)
    if actor_row is None or actor_row.kind != "human":
        raise reject(BAD_CREDENTIALS, message)
    human = await find_human(conn, actor_row.id)
    if human is None or human.auth_hash is None:
        raise reject(BAD_CREDENTIALS, message)
    if not verify_password(password, human.auth_hash):
        raise reject(BAD_CREDENTIALS, message)
    return actor_row


async def authenticate_ui(
    conn,
    *,
    session: str | None,
    presentation: str,
    project_id: str | None = None,
    roles: set[str] | None = None,
) -> ActorRow:
    """The UI's REST doors: the session cookie first, then the pasted bearer (docs/08 Auth, KBN-96).

    One rule for whichever credential the request carries, below every UI door:
    a cookie that presents an actor authenticates it (the role gate runs on it
    exactly as on a bearer), a cookie that presents nobody — a value that does
    not verify, one naming an actor the board never made, one naming an actor
    who is not a member of the project the route acts on — falls through to
    the bearer, and the bearer path's own refusal answers when that carries
    nothing either. The bearer keeps working unchanged: the paste path of a
    single-user deployment is untouched.
    """

    if session:
        who = await authenticate_session(
            conn, session=session, project_id=project_id, roles=roles
        )
        if who is not None:
            return who
    return await authenticate(
        conn, presentation=presentation, project_id=project_id, roles=roles
    )


async def authenticate_session(
    conn,
    *,
    session: str,
    project_id: str | None = None,
    roles: set[str] | None = None,
) -> ActorRow | None:
    """The actor a session cookie presents, or None when it presents nobody.

    The signature is the cookie's own (std lib HMAC over `auth.session_secret`,
    `core/session.py`); what it authenticates is the actor row it names — and,
    when the door carries a project, the membership the actor holds there
    (docs/05: the role model is per-project membership). A cookie naming an
    actor who is not a member of the project the route acts on presents nobody
    FOR THAT PROJECT and answers None, so the caller falls through to the
    bearer exactly as it does for a value that does not verify: the cookie's
    reach is the projects its actor belongs to, the membership row being the
    bearer-scope analogue (docs/06: a credential's reach is the projects it
    was issued for — review round 1, KBN-96; a cookie wider than any bearer
    the board can mint contradicts the model). The role gate is not new and
    does run: `_role_check`, the guard `authenticate` runs — a member without
    the role a door needs is refused, not fallen through, because the cookie
    does present someone for the project.
    """

    actor_id = verify_session(session)
    if actor_id is None:
        return None
    who = await find_actor(conn, actor_id)
    if who is None:
        return None
    if project_id is not None:
        member = await find_member(conn, project_id=project_id, actor_id=who.id)
        if member is None:
            return None
    await _role_check(conn, project_id=project_id, roles=roles, actor_row=who)
    return who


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
      claim sets `working`, a close with no remaining live lease sets `idle`,
      the sweep `offline`, and the agent controls (KBN-91) set `paused`
      through the pause door and `idle` through its resume.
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


# ---------------------------------------------------------------------------
# Agent controls (KBN-91): the Agents page's human acts (docs/08 Agents —
# "Actions: pause (excluded from `next_task`), rotate token").
# ---------------------------------------------------------------------------

#: The roles the Agents page's supervision acts gate to. The skills library's
#: `WRITE_ROLES` precedent (KBN-87): an act that changes agent behavior is a
#: configuration act, and docs/05's role table gives `member` only card work
#: ("claim cards, move own cards, comment") and `viewer` read-only — pause
#: belongs to neither. Pause and resume are the supervision half of the family;
#: rotation gates to the owner power docs/05 names (`rotate_token`).
CONTROL_ROLES = frozenset({"owner", "maintainer"})


async def _supervisor(conn, *, project_id: str, caller_id: str, act: str) -> None:
    """The gate pause and resume pass: a human holding owner or maintainer.

    Two gates, in this order. The KIND gate — the card's named reading ("a
    non-human caller is refused", the request_merge human-only precedent: an
    agent asked a human-only act answers `ROLE_REQUIRED`) — runs first, because
    it is the more precise fact: an agent registered with an owner membership
    role (registration takes any role of `MEMBER_ROLES`) passes the ROLE gate
    below, and the KIND gate is what keeps it out. The ROLE gate is the filing's
    narrower reading of the two it put on the table (the skills `WRITE_ROLES`
    precedent over the human-supervision reading): a supervision act that
    changes agent behavior is a configuration act.
    """

    who = await actor(conn, caller_id)
    if who.kind != "human":
        raise reject(
            ROLE_REQUIRED,
            f"{act} is a human act; {who.name} is an agent",
            details={"kind": who.kind},
        )
    role = await role_of(conn, project_id=project_id, actor_id=caller_id)
    if role not in CONTROL_ROLES:
        raise reject(
            ROLE_REQUIRED,
            f"{act} needs one of roles {sorted(CONTROL_ROLES)} on this project",
            legal=sorted(CONTROL_ROLES),
            details={"role": role},
        )


async def pause_agent(conn, *, project_id: str, caller_id: str, actor_id: str) -> AgentRow:
    """Pause: the status moves to `paused`, composed on `set_status` — the
    audited writer the registered `agent.status_changed` event rides, and whose
    no-op semantics are the established answer: pausing an already-paused agent
    lands nothing and answers the unchanged status, not a refusal (the card's
    reading names the refused callers — the live-lease holder, the non-human,
    the non-paused resume — and the no-op write is none of them).

    The live-lease guard is the card's recorded narrower reading: "mid-attempt
    control is the lease lifecycle (expiry, release), not pause". An agent
    holding a live lease is refused `CONFLICT` — the write collides with state
    already recorded, the lease row — and the details name the card each lease
    holds and its expiry, the facts the caller acts on (finish or release the
    lease, then pause). The guard reads `live_for` inside the door's write
    transaction (`BEGIN IMMEDIATE`), so the read cannot be matched by another
    process's claim: the claim's own rule, docs/09-enforcement.

    The target check runs before the guard: a target with no `agents` row
    answers `UNKNOWN_ACTOR` "only agents carry a status" — the fact `set_status`
    itself states — so a human target never meets the lease guard over the
    human lease the escalation layer holds.
    """

    await _supervisor(conn, project_id=project_id, caller_id=caller_id, act="pausing an agent")
    agent = await find_agent(conn, actor_id)
    if agent is None:
        raise reject(UNKNOWN_ACTOR, "only agents carry a status")
    leases = await live_for(conn, actor_id=actor_id)
    if leases:
        holder = await actor(conn, actor_id)
        entries: list[dict[str, Any]] = []
        for lease in leases:
            card = await find_card_row(conn, lease.card_id)
            if card is None:
                # Unreachable under the FK (a lease names a card that exists);
                # the honest answer to a dangling name is the id-naming code,
                # never a silent fall back to the id in the details.
                raise reject(
                    UNKNOWN_CARD,
                    f"the live lease names card {lease.card_id}, which no card answers",
                    details={"card": lease.card_id},
                )
            entries.append(
                {"card": card.key, "lease_expires_at": lease.lease_expires_at}
            )
        raise reject(
            CONFLICT,
            f"{holder.name} holds a live lease "
            f"({', '.join(entry['card'] for entry in entries)}); "
            "pause refuses mid-attempt control — the lease lifecycle "
            "(expiry or release) settles it first",
            details={"leases": entries},
        )
    return await set_status(conn, project_id=project_id, actor_id=actor_id, status="paused")


async def resume_agent(conn, *, project_id: str, caller_id: str, actor_id: str) -> AgentRow:
    """Resume: the status returns to `idle` (the card's recorded reading), the
    same gate and the same target check as pause, and the write is `set_status`
    itself — the registered event rides it.

    A non-paused agent is refused `ILLEGAL_MOVE` — the move-shaped reading of
    the filing's two: the act names its required prior state (`paused`) and the
    agent stands in another, the claim gate's shape ("only a `ready` card may
    be claimed; {key} is in {stage}"). The details carry the current status —
    the fact the caller acts on: the agent is `working` (the work settles),
    `idle` (nothing to resume) or `offline`. The live-lease pause refuses
    `CONFLICT` because its collision is with a *separate* recorded row (the
    lease); this refusal collides with the status column itself, the act's own
    precondition.
    """

    await _supervisor(conn, project_id=project_id, caller_id=caller_id, act="resuming an agent")
    agent = await find_agent(conn, actor_id)
    if agent is None:
        raise reject(UNKNOWN_ACTOR, "only agents carry a status")
    if agent.status != "paused":
        holder = await actor(conn, actor_id)
        raise reject(
            ILLEGAL_MOVE,
            f"only a paused agent may be resumed; {holder.name} is {agent.status}",
            details={"status": agent.status},
        )
    return await set_status(conn, project_id=project_id, actor_id=actor_id, status="idle")


async def rotate_token(
    conn, *, project_id: str, caller_id: str, actor_id: str
) -> tuple[TokenRow, str]:
    """Rotate: the agent's live tokens in the project are revoked and one new
    token is issued — in the caller's one transaction (docs/09-security: agent
    tokens are "rotatable from the UI"; docs/05: "rotation means issuing a new
    one and revoking the old"). A refused rotation lands nothing: the gate runs
    before any write, and the door's transaction rolls the whole act back.

    The gate is the owner power docs/05 names — `owner` holds "token issuance" —
    recorded by `issue_token`'s own docstring, not an invention. The KIND gate
    is not built here: the card names the owner power for rotation, and roles
    are assigned by the server (docs/05), so an agent registered with an owner
    membership role is a registration fact the door does not second-guess.

    The recorded readings this composes (KBN-91):

    * **the revocation scope** — the agent's live tokens whose scopes carry
      `project:<project_id>`: a token scoped to another project is not this
      project's token, and revoking it would overreach. The liveness half (not
      revoked, not expired) is `live_tokens_for`'s read; the scope membership
      is this rule, parsed the way `authenticate` parses it.
    * **the event count** — one `token.revoked` per revoked live token, the
      shape `revoke` already answers per call: the event row is the feed copy
      of each revocation fact, and the fact lives in the `revoked_at` column
      of each row. The registered payload `{actor_id}` carries no token id
      either way. The one `token.issued` rides with the new token, from
      `issue_token` itself.
    * **the new token** — issued by `issue_token` with its established defaults:
      the issuing project's scope (docs/06 amendment: issuing implies
      `project:<project_id>`), no expiry, and no inheritance of the revoked
      tokens' extra scopes — the card names "one new token", and the CLI's
      `token issue` stays the path for a scoped mint.
    * **the raw value** — exists only in the returned pair, the established
      shape; the old bearer answers `UNKNOWN_TOKEN` through `authenticate`'s
      existing revoked-token mechanism, nothing new here.
    """

    role = await role_of(conn, project_id=project_id, actor_id=caller_id)
    if role != "owner":
        raise reject(
            ROLE_REQUIRED,
            "token issuance is an owner power (docs/05); rotation needs it on this project",
            legal=["owner"],
            details={"role": role},
        )
    agent = await find_agent(conn, actor_id)
    if agent is None:
        holder = await actor(conn, actor_id)
        raise reject(
            UNKNOWN_ACTOR,
            f"{holder.name} is not an agent; the agents family rotates agents' tokens",
        )
    scope = project_scope(project_id)
    for token in await live_tokens_for(conn, actor_id=actor_id):
        if scope not in json.loads(token.project_scopes):
            continue  # scoped to another project: not this project's token to revoke
        await revoke_token(conn, token.id)
        await publish(
            conn,
            module=MODULE,
            type="token.revoked",
            project_id=project_id,
            actor_id=actor_id,
            payload={"actor_id": actor_id},
        )
    return await issue_token(conn, project_id=project_id, actor_ref=actor_id, scopes=[])
