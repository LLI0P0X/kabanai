"""The translation queue, walked end to end (docs/06-jobs, docs/03-notes, KBN-93).

One test per acceptance leg, each walking the real doors — the CLI for the
board-side walk, the served REST routes for the consumer side — because the
queue's promise is a promise about rows and refusals a real consumer would
read: a refinement edit enqueues (and a second enqueue of the same triple
changes nothing), a `jobs:*` token claims and receives the source, an empty
queue answers `NO_JOB`, a dead lease returns the job to the pool, a result
lands in `cards.i18n` and the board's existing projection turns the stale
badge real with no UI change, a fail retries to `translation.max_attempts`
and then lands `failed`, and two claimants racing for one job produce exactly
one winner (the `tests/test_claim_race.py` shape, on the queue).

The settings these tests move are env overrides of the named keys
(`translation.mode`, `lease.agent_ttl_min`, `housekeeping.tick_s`) — the same
chain `tests/test_lease_expiry.py` drives — so no service holds a literal the
test had to agree with.
"""

import asyncio
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import sqlalchemy as sa
from fastapi.testclient import TestClient
from kabanai.core import dtime
from kabanai.core.db import busy_timeout_ms, readonly, transaction
from kabanai.events.bus import feed
from kabanai.main import REFUSAL_STATUS, create_app, housekeeping
from kabanai.modules.cards.service import find_card
from kabanai.modules.jobs.repo import for_card

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The settings keys these tests move, all named keys rather than numbers a
#: service invented: translation on, the job lease window one minute (the
#: shortest the expiry leg can age past), and the housekeeping tick
#: non-positive — docs/09's documented hook (sweep once, then stop).
MODE_ON = {"KABANAI_TRANSLATION__MODE": "api"}
LEASE_WINDOW = {
    "KABANAI_LEASE__AGENT_TTL_MIN": "1",
    "KABANAI_HOUSEKEEPING__TICK_S": "0",
}

#: The share of the store's lock wait the race harness may spend waiting for
#: the other claimant's pick — the bound `tests/test_claim_race.py` derives
#: from the setting rather than writing a literal beside it.
HANDOFF_SHARE = 0.2
GUARD_HANDOFF_S = f"{busy_timeout_ms() * HANDOFF_SHARE / 1000:.3f}"

#: The driver one claimant runs, as its own process. The pick is wrapped so
#: the wait sits between the read and the write: the wrapper returns whatever
#: the real query returned and answers nothing itself — the same harness the
#: card-claim race keeps, on the queue's own guard read.
CHILD = '''\
# One claimant, one process: resolve the project and the actor, open one
# transaction, claim. argv: <marker-dir> <slot> <rivals> <wait-s> <project> <actor>

import asyncio
import json
import sys
import time
from pathlib import Path

from kabanai.core.db import transaction
from kabanai.core.errors import Rejected, refusal as render_refusal
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.jobs.service import claim as claim_job
from kabanai.modules.projects.service import project_id

MARKERS = Path(sys.argv[1])
SLOT = sys.argv[2]
RIVALS = int(sys.argv[3])
WAIT = float(sys.argv[4])
PROJECT = sys.argv[5]
ACTOR = sys.argv[6]

SERVICE = sys.modules["kabanai.modules.jobs.service"]
REAL_PICK = SERVICE.next_queued


def others_have_read() -> bool:
    """Every other claimant has already read the queue on this project."""

    wanted = [MARKERS / f"pick-{other}" for other in range(1, RIVALS + 1)]
    return all(path.name != f"pick-{SLOT}" and path.exists() for path in wanted)


async def guarded_pick(conn, *, project_ids):
    job = await REAL_PICK(conn, project_ids=project_ids)
    (MARKERS / f"pick-{SLOT}").write_text("read")
    deadline = time.monotonic() + WAIT
    while not others_have_read() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    return job


SERVICE.next_queued = guarded_pick


async def drive() -> dict:
    async with transaction() as conn:
        who = await actor_of(conn, ACTOR)
        scope = await project_id(conn, PROJECT)
        return await claim_job(conn, project_ids=[scope], actor_id=who.id)


try:
    print(json.dumps(asyncio.run(drive())))
except Rejected as exc:
    print(json.dumps(render_refusal(exc)), file=sys.stderr)
    raise SystemExit(1)
'''


def served() -> TestClient:
    """A TestClient over its own server instance, so its door is its own too
    (the `tests/test_rest_transport.py` pattern)."""

    application, _door = create_app()
    return TestClient(application)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _walk(call, steps: list[list[str]]) -> None:
    for argv in steps:
        code, _body, err = call(argv)
        assert code == 0, f"the board refused a legal step: {err}"


def _project(call, *, lang: str = "de") -> None:
    """A project whose owner reads the language the queue will enqueue for."""

    _walk(
        call,
        [["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox", "--lang", lang]],
    )


#: The move into the stage the enqueue rule reads, shared by the walks.
_TO_REFINEMENT = [
    "card", "move", "KBN-1", "--to", "refinement",
    "--actor", "llipox", "--reason", "walk",
]


def _refinement_card(call, title: str = "a card to translate") -> None:
    _walk(
        call,
        [
            ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title],
            _TO_REFINEMENT,
        ],
    )


def _edit(call, title: str) -> None:
    code, _body, err = call(["card", "update", "KBN-1", "--actor", "llipox", "--title", title])
    assert code == 0, f"the board refused the edit: {err}"


def _jobs_token(call, *, project: str = "kaban", actor: str = "llipox") -> str:
    code, body, err = call(
        ["token", "issue", "--project", project, "--actor", actor, "--scope", "jobs:translate"]
    )
    assert code == 0, f"the board refused to mint a jobs token: {err}"
    return str(body["token"])


def _board_token(call, *, project: str = "kaban", actor: str = "llipox") -> str:
    code, body, err = call(["token", "issue", "--project", project, "--actor", actor])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


async def _card_row(card_ref: str):
    async with readonly() as conn:
        return await find_card(conn, card_ref)


async def _jobs(card_ref: str):
    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return await for_card(conn, card_id=card.id)


async def _events(card_ref: str, *types: str):
    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        rows = await feed(conn, card_id=card.id, type_in=set(types) if types else None)
        return [(row.type, row.payload) for row in rows]


async def _damage_i18n(card_ref: str, value: str) -> None:
    """Write unparseable text into `cards.i18n`, past every verb — the
    `test_scan_column_shape._poison` pattern: a guard is proven against the
    store, not against a mocked row, so the damage is a direct write no service
    made."""

    async with transaction() as conn:
        card = await find_card(conn, card_ref)
        await conn.execute(
            sa.text("update cards set i18n = :value where id = :card"),
            {"value": value, "card": card.id},
        )


def test_a_refinement_edit_enqueues_and_the_same_triple_never_doubles(
    monkeypatch, call
) -> None:
    """The change leg (docs/04-i18n): a canonical edit at refinement under
    `translation.mode != off` enqueues, and a second enqueue of the same
    `(card_id, lang, src_hash)` is the idempotency the DDL declares — no
    duplicate row, no second feed copy."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="first text")
    _edit(call, "second text")  # H0 -> H1: one row, one feed copy

    rows = asyncio.run(_jobs("KBN-1"))
    assert [row.lang for row in rows] == ["de"], "one language, one row"
    first_hash = rows[0].src_hash
    queued = asyncio.run(_events("KBN-1", "job.queued"))
    assert len(queued) == 1, "the enqueue is audited once"
    assert queued[0][1] == {"lang": "de", "src_hash": first_hash}

    _edit(call, "first text")  # H1 -> H0: a different triple, a second row
    _edit(call, "second text")  # H0 -> H1 again: the guard read finds the row

    rows = asyncio.run(_jobs("KBN-1"))
    assert len(rows) == 2, f"the cycle doubled the queue: {[(r.lang, r.src_hash) for r in rows]}"
    assert {row.src_hash for row in rows} == {first_hash, rows[1].src_hash}
    queued = asyncio.run(_events("KBN-1", "job.queued"))
    hashes = [payload["src_hash"] for _type, payload in queued]
    assert len(queued) == 2, "the new triple is audited"
    assert hashes.count(first_hash) == 1, "the idempotent enqueue emitted no second feed copy"


def test_creates_moves_and_edits_outside_the_rule_enqueue_nothing(monkeypatch, call) -> None:
    """The narrower reading (KBN-93): "refinement" reads as the stage — a
    create is not a change, a move changes no canonical text, an edit at any
    other stage keeps drift visible instead of enqueueing, and with
    `translation.mode=off` (the default) even a refinement edit enqueues
    nothing."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _walk(
        call,
        [
            [
                "card", "add", "--project", "kaban",
                "--actor", "llipox", "--title", "a card to translate",
            ]
        ],
    )
    assert asyncio.run(_jobs("KBN-1")) == [], "a create is not a change"

    _walk(call, [_TO_REFINEMENT])
    assert asyncio.run(_jobs("KBN-1")) == [], "a move changes no canonical text"

    monkeypatch.setenv("KABANAI_TRANSLATION__MODE", "off")
    _edit(call, "an edit with the mode off")
    assert asyncio.run(_jobs("KBN-1")) == [], "the mode gate holds"

    monkeypatch.setenv("KABANAI_TRANSLATION__MODE", "api")
    _walk(
        call,
        [["card", "move", "KBN-1", "--to", "ready", "--actor", "llipox", "--reason", "walk"]],
    )
    _edit(call, "an edit at ready")
    assert asyncio.run(_jobs("KBN-1")) == [], "drift outside refinement stays visible"


def test_the_language_set_is_the_projects_humans_languages(monkeypatch, call) -> None:
    """KBN-93's recorded reading: the queue enqueues for the distinct
    `default_lang` of the project's humans — any language each carries, the
    owner's decision of 2026-12-22 — and a shared language is one row, not two.

    The canonical `en` is **not excluded** (the review round-1 pin): a human
    carrying the schema default `en` (actors/models.py:37, the CLI's own
    `--lang` default) enqueues its `en` row like any other, so a project whose
    humans are all `en` has a queue rather than an empty one. Excluding `en`
    would decide that boundary in code the docs never name."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _walk(
        call,
        [
            ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox", "--lang", "de"],
            ["human", "add", "nadia", "--project", "kaban", "--role", "member", "--lang", "fr"],
            ["human", "add", "oskar", "--project", "kaban", "--role", "member", "--lang", "de"],
            # No `--lang`: the schema default `en`, the boundary this leg pins.
            ["human", "add", "ivan", "--project", "kaban", "--role", "member"],
            ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", "to translate"],
            _TO_REFINEMENT,
        ],
    )
    _edit(call, "the text to translate")

    rows = asyncio.run(_jobs("KBN-1"))
    assert sorted(row.lang for row in rows) == ["de", "en", "fr"], (
        "distinct languages, one row each — and the schema-default `en` is not excluded"
    )


def test_a_jobs_token_claims_and_an_empty_queue_answers_no_job(monkeypatch, call) -> None:
    """The claim leg (docs/06-jobs): the bearer receives the contract's shape
    and the card's current canonical text; the row is leased inside the
    `lease.agent_ttl_min` window; the queue with nothing queued answers
    `NO_JOB`, the sibling of `NO_TASK`."""

    for name, value in {**MODE_ON, **LEASE_WINDOW}.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="the source text")
    _edit(call, "the text to translate")
    token = _jobs_token(call)

    with served() as client:
        asked = client.post("/jobs/translations/claim", headers=bearer(token))
        assert asked.status_code == 200
        job = asked.json()["job"]
        assert job["lang"] == "de"
        assert job["src_hash"]
        assert job["source"]["title"] == "the text to translate"
        assert job["source"]["description"] == ""

        again = client.post("/jobs/translations/claim", headers=bearer(token))
        assert again.status_code == REFUSAL_STATUS
        body = again.json()["error"]
        assert body["code"] == "NO_JOB", f"the empty queue answered {body}"

    rows = asyncio.run(_jobs("KBN-1"))
    assert len(rows) == 1 and rows[0].status == "leased"
    assert rows[0].id == job["id"]
    assert rows[0].lease_expires_at is not None, "the lease carries its stamp"
    claimed = asyncio.run(_events("KBN-1", "job.claimed"))
    assert len(claimed) == 1 and claimed[0][1]["lang"] == "de"


def test_a_dead_lease_returns_the_job_to_the_queue(monkeypatch, call) -> None:
    """The expiry leg, the attempts machinery walked (docs/03-notes): the
    housekeeping sweep re-queues a dead worker's job — claimable again, no
    attempt charged (KBN-93's recorded reading) — and audits the return."""

    for name, value in {**MODE_ON, **LEASE_WINDOW}.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="a card to translate")
    _edit(call, "the text to translate")
    token = _jobs_token(call)

    with served() as client:
        job = client.post("/jobs/translations/claim", headers=bearer(token)).json()["job"]

    real = dtime.now
    monkeypatch.setattr(dtime, "now", lambda: real() + timedelta(minutes=2))
    asyncio.run(housekeeping())

    rows = asyncio.run(_jobs("KBN-1"))
    assert rows[0].status == "queued", "the dead worker's job is claimable again"
    assert rows[0].lease_expires_at is None, "the lease is over"
    assert rows[0].attempts == 0, "a dead worker is not a verdict on the translation"
    requeued = asyncio.run(_events("KBN-1", "job.queued"))
    assert len(requeued) == 2, "the enqueue and the sweep's return are both audited"

    with served() as client:
        again = client.post("/jobs/translations/claim", headers=bearer(token))
        assert again.status_code == 200
        assert again.json()["job"]["id"] == job["id"], "the same job is claimable again"


def test_the_result_lands_and_the_projection_badge_goes_real(monkeypatch, call) -> None:
    """The result leg (docs/06-jobs, docs/08): the posted translation is
    validated and stored under the job's `src_hash`; the board's existing
    projection turns the stale badge real with no UI change — up-to-date
    while the hash matches, stale once the canonical text moves on. Over-cap
    text is `BUDGET`, never truncated, and the refusal rolls the whole
    transaction back."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="the source text")
    _edit(call, "the text to translate")
    jobs_token = _jobs_token(call)
    board_token = _board_token(call)

    with served() as client:
        job = client.post("/jobs/translations/claim", headers=bearer(jobs_token)).json()["job"]
        landed = client.post(
            f"/jobs/translations/{job['id']}/result",
            headers=bearer(jobs_token),
            json={"title": "Der zu uebersetzende Text", "description": "uebersetzt"},
        )
        assert landed.status_code == 200
        assert landed.json()["job"]["status"] == "done"

        board = client.get("/projects/kaban/cards", headers=bearer(board_token)).json()
        row = next(row for row in board if row["key"] == "KBN-1")
        assert row["translation"] == {"stale": False, "title": "Der zu uebersetzende Text"}

        # The canonical text moves on: the entry exists but no longer matches —
        # the badge turns real (docs/08: the user's language, stale badge).
        code, _body, err = call(
            ["card", "update", "KBN-1", "--actor", "llipox", "--title", "moved on"]
        )
        assert code == 0, err
        board = client.get("/projects/kaban/cards", headers=bearer(board_token)).json()
        row = next(row for row in board if row["key"] == "KBN-1")
        assert row["translation"] == {"stale": True, "title": None}

        # The over-cap result: measured and refused, the job stays leased and
        # the stored entry untouched — the refusal rolls the transaction back.
        second = client.post(
            "/jobs/translations/claim", headers=bearer(jobs_token)
        ).json()["job"]
        refused = client.post(
            f"/jobs/translations/{second['id']}/result",
            headers=bearer(jobs_token),
            json={"title": "x" * 81, "description": "ok"},
        )
        assert refused.status_code == REFUSAL_STATUS
        body = refused.json()["error"]
        assert body["code"] == "BUDGET"
        assert body["details"]["cap"] == 80

    card = asyncio.run(_card_row("KBN-1"))
    i18n = json.loads(card.i18n)
    assert i18n["de"]["src_hash"] == job["src_hash"], "stored under the job's own src_hash"
    assert i18n["de"]["title"] == "Der zu uebersetzende Text"
    assert i18n["de"]["translated_at"], "the entry carries its moment"
    done = asyncio.run(_events("KBN-1", "job.done"))
    assert len(done) == 1

    rows = asyncio.run(_jobs("KBN-1"))
    by_id = {row.id: row for row in rows}
    assert by_id[second["id"]].status == "leased", "the refused result left the job leased"
    assert by_id[second["id"]].error is None


def test_a_damaged_i18n_column_refuses_the_result_with_its_named_code(monkeypatch, call) -> None:
    """The damaged-column discipline (docs/06 06-conventions, review round 1):
    `store_translation` reads the column through `parse_column`, so text that
    does not parse into the shape docs/03 declares for `i18n` is refused
    `MALFORMED_COLUMN` naming the card and the column. The job stays leased and
    nothing lands — and no raw `JSONDecodeError` escapes the service the way an
    unguarded `json.loads` would let one out, the failure mode AGENTS.md names."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="a card to translate")
    _edit(call, "the text to translate")
    token = _jobs_token(call)

    with served() as client:
        job = client.post("/jobs/translations/claim", headers=bearer(token)).json()["job"]
        asyncio.run(_damage_i18n("KBN-1", "{de: broken"))
        refused = client.post(
            f"/jobs/translations/{job['id']}/result",
            headers=bearer(token),
            json={"title": "Der Text", "description": "uebersetzt"},
        )

    assert refused.status_code == REFUSAL_STATUS
    body = refused.json()["error"]
    assert body["code"] == "MALFORMED_COLUMN"
    assert body["details"] == {"card": "KBN-1", "column": "i18n"}

    rows = asyncio.run(_jobs("KBN-1"))
    assert rows[0].status == "leased", "the refused result left the job leased"
    card = asyncio.run(_card_row("KBN-1"))
    assert card.i18n == "{de: broken", "nothing landed over the damaged column"


def test_a_fail_retries_to_the_cap_then_lands_failed(monkeypatch, call) -> None:
    """The fail leg (docs/03-notes): every post is charged and audited, the
    job re-queues until `translation.max_attempts` (the default 3), then lands
    `failed` with the error — no silent retry, no success for a refusal."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="a card to translate")
    _edit(call, "the text to translate")
    token = _jobs_token(call)

    with served() as client:
        for expected in (1, 2):
            job = client.post("/jobs/translations/claim", headers=bearer(token)).json()["job"]
            failed = client.post(
                f"/jobs/translations/{job['id']}/fail",
                headers=bearer(token),
                json={"error": "the provider is unreachable"},
            )
            assert failed.status_code == 200
            assert failed.json()["job"]["status"] == "queued", "the job retries"
            assert failed.json()["job"]["attempts"] == expected

        job = client.post("/jobs/translations/claim", headers=bearer(token)).json()["job"]
        capped = client.post(
            f"/jobs/translations/{job['id']}/fail",
            headers=bearer(token),
            json={"error": "the provider is still unreachable"},
        )
        assert capped.json()["job"]["status"] == "failed"
        assert capped.json()["job"]["attempts"] == 3

        # The cap is reached: a fourth fail is a refusal, not a success.
        fourth = client.post(
            f"/jobs/translations/{job['id']}/fail",
            headers=bearer(token),
            json={"error": "one more"},
        )
        assert fourth.status_code == REFUSAL_STATUS
        assert fourth.json()["error"]["code"] == "CONFLICT"

    rows = asyncio.run(_jobs("KBN-1"))
    assert len(rows) == 1
    assert rows[0].status == "failed" and rows[0].attempts == 3
    assert rows[0].error == "the provider is still unreachable"
    failed_events = asyncio.run(_events("KBN-1", "job.failed"))
    assert [payload["attempts"] for _type, payload in failed_events] == [1, 2, 3]
    queued_events = asyncio.run(_events("KBN-1", "job.queued"))
    assert len(queued_events) == 1, "the fail is the audited fact; the retry is the row's life"


def test_every_refusal_on_the_jobs_routes_carries_its_named_code(monkeypatch, call) -> None:
    """No route softens a check (docs/06-jobs): the bearer gate, the unknown
    id, the foreign project and the wrong job state each answer their named
    code through the app's 403 renderer."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="a card to translate")
    _edit(call, "the text to translate")
    _walk(
        call,
        [
            ["project", "add", "kild", "--prefix", "KLD", "--owner", "pavel", "--lang", "fr"],
            ["card", "add", "--project", "kild", "--actor", "pavel", "--title", "another card"],
            ["card", "move", "KLD-1", "--to", "refinement", "--actor", "pavel", "--reason", "walk"],
            ["card", "update", "KLD-1", "--actor", "pavel", "--title", "the other text"],
        ],
    )
    kaban_jobs = _jobs_token(call)
    kaban_board = _board_token(call)
    kild_jobs = _jobs_token(call, project="kild", actor="pavel")

    with served() as client:
        # The bearer gate: a board-only token reaches no jobs route.
        gate = client.post("/jobs/translations/claim", headers=bearer(kaban_board))
        assert gate.status_code == REFUSAL_STATUS
        assert gate.json()["error"]["code"] == "SCOPE_DENIED"
        assert gate.json()["error"]["legal"] == ["jobs:translate"]

        # An unknown id is named, not guessed.
        unknown = client.post(
            "/jobs/translations/nope/result",
            headers=bearer(kaban_jobs),
            json={"title": "x", "description": "y"},
        )
        assert unknown.status_code == REFUSAL_STATUS
        assert unknown.json()["error"]["code"] == "UNKNOWN_JOB"

        # A foreign project's job is refused by the bearer that does not reach it.
        kild_job = client.post(
            "/jobs/translations/claim", headers=bearer(kild_jobs)
        ).json()["job"]
        foreign = client.post(
            f"/jobs/translations/{kild_job['id']}/result",
            headers=bearer(kaban_jobs),
            json={"title": "x", "description": "y"},
        )
        assert foreign.status_code == REFUSAL_STATUS
        assert foreign.json()["error"]["code"] == "SCOPE_DENIED"

        # A job that is not leased refuses the result: claim it, land it, ask again.
        mine = client.post("/jobs/translations/claim", headers=bearer(kaban_jobs)).json()["job"]
        client.post(
            f"/jobs/translations/{mine['id']}/result",
            headers=bearer(kaban_jobs),
            json={"title": "Der Text", "description": "uebersetzt"},
        )
        twice = client.post(
            f"/jobs/translations/{mine['id']}/result",
            headers=bearer(kaban_jobs),
            json={"title": "Der Text", "description": "uebersetzt"},
        )
        assert twice.status_code == REFUSAL_STATUS
        assert twice.json()["error"]["code"] == "CONFLICT"
        assert twice.json()["error"]["details"] == {"status": "done"}

        # An unusable bearer is the actors module's answer, rendered unchanged.
        bad = client.post("/jobs/translations/claim", headers=bearer("not-a-token"))
        assert bad.status_code == REFUSAL_STATUS
        assert bad.json()["error"]["code"] == "UNKNOWN_TOKEN"


def test_two_processes_racing_for_one_job_answer_one_winner(board, call, monkeypatch) -> None:
    """Exactly one lease survives a cross-process race for one job (docs/06-jobs:
    the same atomic machinery as `claim_task`); the loser answers `NO_JOB`, and
    the race audits one lease — the `tests/test_claim_race.py` promise, on the
    queue."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="one job wins")
    _edit(call, "the text to translate")

    markers = Path(board).parent / "race-markers"
    markers.mkdir()
    driver = Path(board).parent / "claimant.py"
    driver.write_text(CHILD)

    racing = [
        subprocess.Popen(
            [
                sys.executable,
                str(driver),
                str(markers),
                slot,
                "2",
                GUARD_HANDOFF_S,
                "kaban",
                "llipox",
            ],
            env={**os.environ, "KABANAI_DB": board, "PYTHONPATH": f"{REPO_ROOT}/backend"},
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for slot in ("1", "2")
    ]
    answers = []
    for process in racing:
        out, err = process.communicate()
        answers.append((process.returncode, out, err))

    winners = [answer for answer in answers if answer[0] == 0]
    losers = [answer for answer in answers if answer[0] != 0]
    assert len(winners) == 1, f"the race produced {len(winners)} winners: {answers}"
    assert len(losers) == 1, f"both claimants walked away with a lease: {answers}"

    (_code, out, _err), = winners
    winner = json.loads(out)
    (_loser_code, _loser_out, loser_err), = losers
    body = json.loads(loser_err)
    assert body["error"]["code"] == "NO_JOB", f"the loser answered something else: {answers}"

    rows = asyncio.run(_jobs("KBN-1"))
    assert len(rows) == 1 and rows[0].status == "leased"
    assert rows[0].id == winner["job"]["id"]
    claimed = asyncio.run(_events("KBN-1", "job.claimed"))
    assert len(claimed) == 1, "the race audited one lease"
