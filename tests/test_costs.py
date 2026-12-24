"""KBN-90's proof shape: the costs dashboard's reads and page.

The card's four acceptance items, and what proves each here (the filing's
pictures are the measurements this file starts from; no JS test framework is
invented — the card says so (filing picture 6), and the recorded build gate
carries the forms):

* **the-aggregates-answer** — the dashboard reads answer cost and tokens per
  project, per agent and per card over time. The data leg walks two agents and
  one human claim over a real board (claim → complete carrying usage, the
  `test_ui_agents.py` shape) and reads `GET /projects/{ref}/costs`; every
  expected number is arithmetic the test states by hand, never a re-run of the
  service's own code. The over-time leg seeds the attempts' stamps by SQL (the
  damaged-usage seeding precedent) so the day grouping is deterministic, and
  pins the stamp reading: the day key is the `started_at` prefix, not
  `ended_at` — one attempt's two stamps land on different days and its tokens
  answer under `started_at`'s.
* **top-cards-find-the-failures** — the top-cards-by-tokens ordering is correct
  on seeded data: the walk gives the card that keeps failing (attempts closed
  `failure` carrying usage — docs/08's re-spec-candidates leg) the largest
  token sum and the per-card list answers it first; a middle card sorts
  between, an equal-token pair sorts by card key (the recorded tie reading),
  and a card no attempt touched answers no row.
* **damaged-usage-refuses-whole** — one attempt whose `usage` will not parse
  (seeded past every verb) refuses the whole read `MALFORMED_COLUMN` through
  the existing guard, the details naming the card AND the attempt (docs/06
  06-conventions, KBN-60's shape); a partial sum would answer the clean row's
  tokens, so the refusal — not a number — is the proof, and no silent skip
  beyond the recorded KBN-86 edge stands in for it.
* **the-page-renders-it** — the Costs view is the fourth client-side view on
  the recorded shape (filing picture 6): the nav pin (the App.tsx union, the
  nav entry, the view switch), the route pin (the page's references against
  the backend's own OpenAPI route table + the module regexes with
  code_only() comment-stripping — the KBN-81/82/84/85/86/88 proof shape), the
  no-door-of-its-own and every-fetch-is-a-GET legs, and the no-new-dependency
  leg (filing picture 5: the deps stay react/react-dom + @tanstack/react-query,
  no charting library).

The recorded readings the legs below rest on (each named in a card comment):

* **door family** — the single door: `GET /projects/{ref}/costs` on the
  attempts router (the module that owns `attempts.usage`, the KBN-86 stats
  door's placement precedent), one body answering the page's cuts —
  `totals`, `agents`, `cards`, `by_day`.
* **usage scan** — the KBN-86 `agent_stats` precedent exactly (filing picture
  2): `ScanColumns.parse_attempt` per row, `scan.refuse()` before any sum, the
  non-Mapping skip edge, bools excluded before numbers.
* **over time** — the day key is the ISO-date prefix of `started_at` (the
  always-present stamp; `ended_at` is nullable), UTC; one over-time grouping,
  the project's day series (docs/08 names one grouping; the per-agent and
  per-card cuts answer totals).
* **per project** — the read is project-scoped; the per-project cut is the
  totals on the project itself; cross-project totals are not this card.
* **top cards** — the metric is `input_tokens + output_tokens` summed per
  card, descending, ties by card key; NO limit (a limit would be a magic
  number and no config key joins with this card) — the per-card list's own
  order IS the top-cards answer, and the head of the list is the re-spec
  candidates.
* **per agent** — every actor the project's attempts name (rows as they
  stand; a human's claim is an attempt too, the KBN-86 no-kind-gate
  precedent), names resolved through the actors module's read, in name order
  (the registry's).
* **sums** — the three keys docs/08's wording names (cost and tokens):
  `input_tokens`, `output_tokens`, `cost_usd` — the KBN-86 totals dict;
  `seconds` joins no cut (the seeded usages carry it, the totals must not).

The source pins read the code, not the prose: `code_only` strips comment lines
(the KBN-85 review probe's helper, the `tests/test_ui_skills.py` precedent —
comments are where recorded readings live and a pin must not pass over a
comment).
"""

import asyncio
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient
from kabanai.core.db import readonly, transaction
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.models import ATTEMPTS
from sqlalchemy import update

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = REPO_ROOT / "frontend"

# The hand-computed usage sums: every cost value is a binary-exact decimal
# (0.25, 0.125, 0.5) so the test's arithmetic is exact equality — the sums
# below are arithmetic the test states, never a re-run of the service's code.
# Each usage carries `seconds` too: docs/03 declares the key, docs/08's Costs
# wording names cost and tokens only, and the totals must not sum it.
_USAGE_A = {"input_tokens": 100, "output_tokens": 200, "cost_usd": 0.25, "seconds": 10}
_USAGE_B = {"input_tokens": 50, "output_tokens": 60, "cost_usd": 0.125, "seconds": 5}
_USAGE_C = {"input_tokens": 300, "output_tokens": 40, "cost_usd": 0.5, "seconds": 7}
_USAGE_D = {"input_tokens": 10, "output_tokens": 20, "cost_usd": 0.125, "seconds": 3}

# The top-cards walk's usages: the failing card's two attempts (closed
# `failure`), a middle card, an equal-token pair and a small success.
_USAGE_FAIL_1 = {"input_tokens": 400, "output_tokens": 500, "cost_usd": 0.5, "seconds": 30}
_USAGE_FAIL_2 = {"input_tokens": 300, "output_tokens": 400, "cost_usd": 0.25, "seconds": 25}
_USAGE_MID = {"input_tokens": 200, "output_tokens": 100, "cost_usd": 0.5, "seconds": 8}
_USAGE_TIE = {"input_tokens": 10, "output_tokens": 10, "cost_usd": 0.25, "seconds": 4}
_USAGE_SMALL = {"input_tokens": 5, "output_tokens": 5, "cost_usd": 0.125, "seconds": 2}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `tests/test_ui_agents.py`
    builds it: one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


def code_only(text: str) -> str:
    """The source without comment lines: comments are where recorded readings
    live, and a pin must read code, not prose. The KBN-85 review probe's helper
    (`tmp/kbn85review/probe.py`), the `tests/test_ui_skills.py` precedent."""

    return "\n".join(
        line for line in text.splitlines()
        if not line.strip().startswith(("//", "*", "/*"))
    )


# ---------------------------------------------------------------------------
# The board's verbs from a test (the `tests/test_ui_agents.py` helpers)
# ---------------------------------------------------------------------------


def _card(call, title: str) -> str:
    code, body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _move(call, key: str, to: str, actor: str = "llipox") -> None:
    code, _body, err = call(
        ["card", "move", key, "--to", to, "--actor", actor, "--reason", f"walk-in: {key}"]
    )
    assert code == 0, f"the board refused the move into {to}: {err}"


def _to_ready(call, key: str) -> None:
    _move(call, key, "refinement")
    _move(call, key, "ready")


def _agent(call, name: str, level: int = 1) -> None:
    code, _body, err = call(
        ["agent", "add", name, "--project", "kaban", "--level", str(level)]
    )
    assert code == 0, f"the board refused the agent: {err}"


def _claim(call, key: str, actor: str) -> str:
    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim of {key} by {actor}: {err}"
    return str(body["attempt"])


def _complete(call, attempt: str, usage: dict | None = None, outcome: str = "success") -> None:
    argv = ["attempt", "complete", attempt, "--outcome", outcome]
    if usage is not None:
        argv += ["--usage-json", json.dumps(usage)]
    code, _body, err = call(argv)
    assert code == 0, f"the board refused the close: {err}"


def _actor_id(name: str) -> str:
    async def find() -> str:
        async with readonly() as conn:
            who = await actor_of(conn, name)
        return who.id

    return asyncio.run(find())


def _costs(client, token: str, ref: str = "kaban"):
    return client.get(f"/projects/{ref}/costs", headers=bearer(token))


# ---------------------------------------------------------------------------
# the-aggregates-answer: the cuts with hand-computed sums
# ---------------------------------------------------------------------------


def test_the_dashboard_answers_the_cuts_with_the_hand_computed_sums(played, call) -> None:
    """the-aggregates-answer: the dashboard reads answer cost and tokens per
    project, per agent and per card over time. The walk: two agents —
    costworker1 completes two cards, costworker2 one — and one HUMAN claim
    (llipox, docs/08's human claim): the per-agent cut groups every actor the
    project's attempts name, rows as they stand, the KBN-86 no-kind-gate
    precedent. Every expected number below is arithmetic the test states by
    hand. The over-time leg seeds the four attempts' stamps by SQL (the
    damaged-usage seeding precedent — the stamps are not columns any verb
    re-writes after the close) so the day grouping is deterministic, and pins
    the stamp reading: attempt A's `ended_at` lands on a THIRD day, and its
    tokens answer under `started_at`'s day — grouping by `ended_at` would put
    them on 2026-03-04 and this leg goes red."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _agent(call, "costworker1", level=1)
    _agent(call, "costworker2", level=1)
    w1 = _actor_id("costworker1")
    w2 = _actor_id("costworker2")
    human = _actor_id("llipox")

    # Card A and B: costworker1 completes one attempt each, carrying usage.
    card_a = _card(call, "the card costworker1 completes first")
    _to_ready(call, card_a)
    attempt_a = _claim(call, card_a, "costworker1")
    _complete(call, attempt_a, _USAGE_A)

    card_b = _card(call, "the card costworker1 completes second")
    _to_ready(call, card_b)
    attempt_b = _claim(call, card_b, "costworker1")
    _complete(call, attempt_b, _USAGE_B)

    # Card C: costworker2 completes one attempt, carrying usage.
    card_c = _card(call, "the card costworker2 completes")
    _to_ready(call, card_c)
    attempt_c = _claim(call, card_c, "costworker2")
    _complete(call, attempt_c, _USAGE_C)

    # Card D: the HUMAN claim — llipox completes it, carrying usage. The
    # dashboard's rows answer as they stand: a human's claim is an attempt too.
    card_d = _card(call, "the card the human owner completes")
    _to_ready(call, card_d)
    attempt_d = _claim(call, card_d, "llipox")
    _complete(call, attempt_d, _USAGE_D)

    # The over-time stamps: seeded by SQL past every verb. A's two stamps
    # land on DIFFERENT days on purpose — the day key must be `started_at`'s
    # prefix (the always-present stamp), never `ended_at`'s.
    async def seed() -> None:
        async with transaction() as conn:
            await conn.execute(
                update(ATTEMPTS)
                .where(ATTEMPTS.c.id == attempt_a)
                .values(
                    started_at="2026-01-02T05:00:00.000000+00:00",
                    ended_at="2026-03-04T05:00:00.000000+00:00",
                )
            )
            await conn.execute(
                update(ATTEMPTS).where(ATTEMPTS.c.id == attempt_b).values(
                    started_at="2026-01-02T18:00:00.000000+00:00"
                )
            )
            await conn.execute(
                update(ATTEMPTS).where(ATTEMPTS.c.id == attempt_c).values(
                    started_at="2026-01-03T00:00:00.000000+00:00"
                )
            )
            await conn.execute(
                update(ATTEMPTS).where(ATTEMPTS.c.id == attempt_d).values(
                    started_at="2026-01-03T12:00:00.000000+00:00"
                )
            )

    asyncio.run(seed())

    with served() as client:
        answer = _costs(client, token)
    assert answer.status_code == 200, answer.text[:200]
    data = answer.json()

    # The one body: the four cuts and nothing else.
    assert set(data) == {"totals", "agents", "cards", "by_day"}, data

    # The per-project cut: every attempt row of the project summed as it
    # stands. By hand: input 100+50+300+10 = 460, output 200+60+40+20 = 320,
    # cost 0.25+0.125+0.5+0.125 = 1.0. The three keys are docs/08's wording
    # (cost and tokens) — `seconds` joins no cut, though every usage carried it.
    assert data["totals"] == {
        "input_tokens": 460,
        "output_tokens": 320,
        "cost_usd": 1.0,
    }, data["totals"]

    # The per-agent cut: name order (the registry's), every actor the attempts
    # name — the two agents and the human. By hand: costworker1 = A+B
    # (input 100+50 = 150, output 200+60 = 260, cost 0.25+0.125 = 0.375);
    # costworker2 = C (300/40/0.5); llipox = D (10/20/0.125).
    assert data["agents"] == [
        {
            "actor_id": w1,
            "name": "costworker1",
            "input_tokens": 150,
            "output_tokens": 260,
            "cost_usd": 0.375,
        },
        {
            "actor_id": w2,
            "name": "costworker2",
            "input_tokens": 300,
            "output_tokens": 40,
            "cost_usd": 0.5,
        },
        {
            "actor_id": human,
            "name": "llipox",
            "input_tokens": 10,
            "output_tokens": 20,
            "cost_usd": 0.125,
        },
    ], data["agents"]

    # The per-card cut AND the top-cards answer in one list: tokens
    # (input+output) descending — C 340, A 300, B 110, D 30 — the read's own
    # order, re-shaped by nothing. By hand per card: A = 100/200/0.25,
    # B = 50/60/0.125, C = 300/40/0.5, D = 10/20/0.125.
    assert data["cards"] == [
        {"card": card_c, "input_tokens": 300, "output_tokens": 40, "cost_usd": 0.5},
        {"card": card_a, "input_tokens": 100, "output_tokens": 200, "cost_usd": 0.25},
        {"card": card_b, "input_tokens": 50, "output_tokens": 60, "cost_usd": 0.125},
        {"card": card_d, "input_tokens": 10, "output_tokens": 20, "cost_usd": 0.125},
    ], data["cards"]

    # The over-time cut: one grouping, by day on `started_at`'s ISO-date
    # prefix (UTC). By hand: 2026-01-02 = A+B (input 150, output 260, cost
    # 0.375); 2026-01-03 = C+D (input 300+10 = 310, output 40+20 = 60, cost
    # 0.5+0.125 = 0.625). A's `ended_at` day (2026-03-04) answers under NO
    # day: the stamp reading is `started_at`, the always-present candidate.
    assert data["by_day"] == [
        {"day": "2026-01-02", "input_tokens": 150, "output_tokens": 260, "cost_usd": 0.375},
        {"day": "2026-01-03", "input_tokens": 310, "output_tokens": 60, "cost_usd": 0.625},
    ], data["by_day"]


def test_the_dashboard_scopes_to_the_project_it_is_read_on(played, call) -> None:
    """The per-project cut's scoping leg (AGENTS.md: "keep scoping every query
    by project"; the KBN-86 review round 2's R2-2 precedent): every leg above
    walks one project, so dropping the join's project filter from
    `attempts.repo.for_project` would go unnoticed. This walk gives one agent
    — a **kild** member — an attempt on a kild card, and the kaban owner an
    attempt on a kaban card: each project's read answers its own rows only.
    Without the filter, kaban's read would sum the kild attempt (and kild's
    the kaban one) and this leg goes red. The read gates no membership: the
    bearer's project scope is the scoping (the KBN-86 stats precedent)."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    kild_token: str = played["tokens"]["kild"]  # type: ignore[index]
    code, _body, err = call(
        ["agent", "add", "crosscost", "--project", "kild", "--level", "1"]
    )
    assert code == 0, f"the board refused the agent: {err}"

    # The kild attempt: a kild card, claimed and completed by the kild agent.
    code, body, err = call(
        [
            "card", "add", "--project", "kild", "--actor", "pavel",
            "--title", "the card crosscost works on in kild",
        ]
    )
    assert code == 0, f"the board refused the kild card: {err}"
    kild_card = str(body["key"])
    _move(call, kild_card, "refinement", actor="pavel")
    _move(call, kild_card, "ready", actor="pavel")
    attempt_kild = _claim(call, kild_card, "crosscost")
    _complete(
        call, attempt_kild,
        {"input_tokens": 90, "output_tokens": 100, "cost_usd": 0.25, "seconds": 9},
    )

    # The kaban attempt: the kaban owner's own card, completed with usage.
    kaban_card = _card(call, "the card the kaban owner completes for the scoping leg")
    _to_ready(call, kaban_card)
    attempt_kaban = _claim(call, kaban_card, "llipox")
    _complete(
        call, attempt_kaban,
        {"input_tokens": 70, "output_tokens": 80, "cost_usd": 0.5, "seconds": 6},
    )

    with served() as client:
        kaban_read = _costs(client, token)
        kild_read = _costs(client, kild_token, ref="kild")
    assert kaban_read.status_code == 200, kaban_read.text[:200]
    assert kild_read.status_code == 200, kild_read.text[:200]

    # By hand: kaban's totals are the kaban attempt only (70/80/0.5) — the
    # kild attempt (90/100/0.25) is another project's row, and the join
    # scopes the row set by the card's project.
    assert kaban_read.json()["totals"] == {
        "input_tokens": 70,
        "output_tokens": 80,
        "cost_usd": 0.5,
    }, kaban_read.json()
    assert kild_read.json()["totals"] == {
        "input_tokens": 90,
        "output_tokens": 100,
        "cost_usd": 0.25,
    }, kild_read.json()
    # The per-agent cuts scope the same way: kaban's names the kaban producer,
    # kild's the kild one.
    assert [row["name"] for row in kaban_read.json()["agents"]] == ["llipox"], kaban_read.json()
    assert [row["name"] for row in kild_read.json()["agents"]] == ["crosscost"], kild_read.json()


# ---------------------------------------------------------------------------
# top-cards-find-the-failures: the ordering docs/08's purpose clause names
# ---------------------------------------------------------------------------


def test_the_top_cards_ordering_finds_the_failing_card(played, call) -> None:
    """top-cards-find-the-failures: docs/08's "top cards by tokens (finds the
    tasks that keep failing — prime candidates for re-spec)". The walk gives
    ONE card two attempts closed `failure` carrying usage (the card that keeps
    failing — by hand: input 400+300 = 700, output 500+400 = 900, tokens
    1600, cost 0.5+0.25 = 0.75), a middle card one success (tokens 300), an
    equal-token pair (10+10 = 20 each) and a small success (tokens 10). The
    per-card list must answer them in tokens order — the failing card FIRST,
    the re-spec candidate docs/08's purpose clause names — ties by card key
    (the recorded tie reading), and the card nobody attempted answers NO row
    (the cut groups attempts; there is nothing to sum behind it)."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _agent(call, "struggler", level=1)

    # The card that keeps failing: two attempts closed `failure` carrying
    # usage. Leaving in_progress belongs to the last recorded attempt's
    # producer (docs/02), so the move back to ready is the struggler's.
    failing = _card(call, "the card that keeps failing")
    _to_ready(call, failing)
    attempt_1 = _claim(call, failing, "struggler")
    _complete(call, attempt_1, _USAGE_FAIL_1, outcome="failure")
    _move(call, failing, "ready", actor="struggler")
    attempt_2 = _claim(call, failing, "struggler")
    _complete(call, attempt_2, _USAGE_FAIL_2, outcome="failure")

    # The middle card: one success, tokens 300.
    middle = _card(call, "the card in the middle")
    _to_ready(call, middle)
    attempt_mid = _claim(call, middle, "struggler")
    _complete(call, attempt_mid, _USAGE_MID)

    # The equal-token pair: tokens 20 each — the tie sorts by card key.
    tie_a = _card(call, "the first of the equal-token pair")
    _to_ready(call, tie_a)
    attempt_ta = _claim(call, tie_a, "struggler")
    _complete(call, attempt_ta, _USAGE_TIE)

    tie_b = _card(call, "the second of the equal-token pair")
    _to_ready(call, tie_b)
    attempt_tb = _claim(call, tie_b, "struggler")
    _complete(call, attempt_tb, _USAGE_TIE)

    # The small success: tokens 10 — last.
    small = _card(call, "the card that succeeded small")
    _to_ready(call, small)
    attempt_small = _claim(call, small, "struggler")
    _complete(call, attempt_small, _USAGE_SMALL)

    # The card nobody attempted: moved to ready, never claimed — it answers
    # no row in the per-card cut.
    untouched = _card(call, "the card nobody attempted")
    _to_ready(call, untouched)

    with served() as client:
        answer = _costs(client, token)
    assert answer.status_code == 200, answer.text[:200]
    cards = answer.json()["cards"]

    # The ordering: tokens (input+output) descending — failing 1600, middle
    # 300, the tie pair 20 each (by card key, the recorded tie reading),
    # small 10 — and the untouched card absent.
    assert [row["card"] for row in cards] == [
        failing,
        middle,
        *sorted([tie_a, tie_b]),
        small,
    ], cards
    by_key = {row["card"]: row for row in cards}
    assert by_key[failing] == {
        "card": failing,
        "input_tokens": 700,  # 400 + 300
        "output_tokens": 900,  # 500 + 400
        "cost_usd": 0.75,  # 0.5 + 0.25
    }, by_key[failing]
    assert untouched not in by_key, cards


# ---------------------------------------------------------------------------
# damaged-usage-refuses-whole: the scan's refusal, the KBN-86 precedent exactly
# ---------------------------------------------------------------------------


def test_a_damaged_usage_column_refuses_the_whole_dashboard_read(played, call) -> None:
    """damaged-usage-refuses-whole (the recorded reading, filing picture 2):
    the dashboard read **is** a scan in the docs/06 06-conventions sense — it
    consults `usage` once per row, so one row whose stored text will not parse
    refuses the **whole** read `MALFORMED_COLUMN` through the existing guard
    (`ScanColumns.parse_attempt` + `refuse`, the KBN-86 `agent_stats`
    precedent), never a partial aggregate. The fixture gives the project one
    clean attempt carrying tokens and one damaged `usage` (seeded past every
    verb, the `test_ui_agents.py` damaged-usage precedent): a partial sum
    would answer the clean row's 100 tokens, so the refusal — not a number —
    is the proof, and the details name the card AND the attempt whose `usage`
    will not parse (docs/06 06-conventions, KBN-60's shape)."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _agent(call, "damagedworker", level=1)

    # The clean attempt: claim, complete with usage.
    clean = _card(call, "the card with the readable usage")
    _to_ready(call, clean)
    attempt_clean = _claim(call, clean, "damagedworker")
    _complete(call, attempt_clean, _USAGE_A)

    # The damaged attempt: claim, complete, then store text that will not parse.
    damaged = _card(call, "the card with the damaged usage")
    _to_ready(call, damaged)
    attempt_damaged = _claim(call, damaged, "damagedworker")
    _complete(call, attempt_damaged)

    async def seed() -> None:
        async with transaction() as conn:
            await conn.execute(
                update(ATTEMPTS).where(ATTEMPTS.c.id == attempt_damaged).values(usage="not json")
            )

    asyncio.run(seed())

    with served() as client:
        answer = _costs(client, token)
    assert answer.status_code == REFUSAL_STATUS, (
        f"the damaged usage answered a partial aggregate instead of refusing: "
        f"{answer.status_code} {answer.text[:200]!r}"
    )
    body = answer.json()
    assert body["error"]["code"] == "MALFORMED_COLUMN", body
    details = body["error"]["details"]
    # The scan names every damaged row it read: the card, the column and the
    # attempt whose `usage` will not parse (docs/06 06-conventions, KBN-60).
    assert details["count"] == 1, details
    pair = details["malformed"][0]
    assert pair["column"] == "usage" and pair["attempt"] == attempt_damaged, details
    assert pair["card"] == damaged, details


# ---------------------------------------------------------------------------
# The bearer: the same authenticate scoped by the project (KBN-83's pattern)
# ---------------------------------------------------------------------------


def test_the_costs_read_authenticates_the_bearer_scoped_by_the_project(played, call) -> None:
    """The auth leg (the registry precedent, `tests/test_ui_agents.py`' bearer
    leg): a token that reaches neither the project, the board, nor the bearer
    scheme is refused the very codes the rest of the GET surface is refused
    with — `SCOPE_DENIED` for another project's token, `UNKNOWN_TOKEN` for one
    that presents nothing — and an unknown project answers `UNKNOWN_PROJECT`
    naming it, never an empty dashboard for a typo (the KBN-88 read sibling's
    own set)."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    other = played["tokens"]["kild"]  # type: ignore[index]

    with served() as client:
        wrong_project = _costs(client, other)
        assert wrong_project.status_code == REFUSAL_STATUS, wrong_project.text[:200]
        assert wrong_project.json()["error"]["code"] == "SCOPE_DENIED", wrong_project.json()

        unknown = client.get("/projects/kaban/costs", headers=bearer("not-a-token"))
        assert unknown.status_code == REFUSAL_STATUS, unknown.text[:200]
        assert unknown.json()["error"]["code"] == "UNKNOWN_TOKEN", unknown.json()

        no_project = client.get("/projects/no-such-project/costs", headers=bearer(token))
        assert no_project.status_code == REFUSAL_STATUS, no_project.text[:200]
        assert no_project.json()["error"]["code"] == "UNKNOWN_PROJECT", no_project.json()


# ---------------------------------------------------------------------------
# the-page-renders-it: the route pin, the nav pin, the no-door legs
# ---------------------------------------------------------------------------


def test_the_page_reads_the_costs_route_and_the_backend_owns_it() -> None:
    """the-page-renders-it's route half (the KBN-85/86/88 proof shape): the
    page's read module reads the costs route (`/projects/{ref}/costs`), and
    the backend's own OpenAPI route table — the working authority — owns that
    GET. pytest cannot run the React page, so this is the fact it can carry;
    the build gate carries the rest."""

    api = code_only((FRONTEND / "src" / "api.ts").read_text(encoding="utf-8"))
    assert re.search(r"/projects/\$\{[^}]+\}/costs`", api), (
        "frontend/src/api.ts no longer reads the costs route "
        "`/projects/{ref}/costs` (docs/08 Costs, KBN-90)"
    )
    application, _door = create_app()
    schema = application.openapi()
    get_paths = {path for path, ops in schema["paths"].items() if "get" in ops}
    assert "/projects/{ref}/costs" in get_paths, (
        "the backend has no GET /projects/{ref}/costs for the dashboard to read"
    )


def test_the_nav_names_the_costs_view() -> None:
    """the-page-renders-it's nav half: the costs view is the FOURTH
    client-side view on the recorded shape (filing picture 6) — the header's
    view union names it, the nav entry sets it, the view switch renders the
    page, and the URL never changes for it (no history call rides the entry:
    the recorded shape's pins are the union, the nav and the switch)."""

    app = code_only((FRONTEND / "src" / "App.tsx").read_text(encoding="utf-8"))
    assert re.search(r'useState<"board" \| "agents" \| "skills" \| "costs">', app), (
        "frontend/src/App.tsx's view union no longer names the costs view "
        "(the fourth client-side view, filing picture 6)"
    )
    assert re.search(r"setView\(\"costs\"\)", app), (
        "frontend/src/App.tsx's nav no longer sets the costs view"
    )
    assert re.search(r"<Costs project=\{project\} token=\{token\} />", app), (
        "frontend/src/App.tsx no longer renders the costs page from the view"
    )
    assert re.search(r'import \{ Costs \} from "\./Costs";', app), (
        "frontend/src/App.tsx no longer imports the costs page"
    )


def test_the_costs_page_holds_no_door_and_renders_no_chart() -> None:
    """the-page-renders-it's provable half: the page module holds no `fetch`
    of its own (every read rides api.ts's fetchCosts — the KBN-85 no-door
    pattern), no write door rides the page or its read module (every fetch is
    a GET — the KBN-84 pattern), and the frontend's deps stay
    react/react-dom + @tanstack/react-query: no charting library, no new
    dependency — the dashboard renders numbers and ordering (filing picture
    5, the narrower reading)."""

    page = code_only((FRONTEND / "src" / "Costs.tsx").read_text(encoding="utf-8"))
    assert "fetch(" not in page, (
        "frontend/src/Costs.tsx grew a fetch of its own — the page calls the "
        "read through the layer module, it holds no door of its own"
    )
    assert re.search(r'import \{[^}]*fetchCosts[^}]*\} from "\./api";', page), (
        "frontend/src/Costs.tsx no longer reads through api.ts's fetchCosts"
    )
    write_door = re.compile(r'method:\s*["\']?(POST|PUT|PATCH|DELETE)')
    api = (FRONTEND / "src" / "api.ts").read_text(encoding="utf-8")
    for name, source in (("Costs.tsx", page), ("api.ts", api)):
        assert not write_door.search(source), (
            f"frontend/src/{name} grew a write door behind the costs page — "
            "the dashboard is a read (docs/08 Costs names no action)"
        )
    deps = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))["dependencies"]
    assert set(deps) == {"react", "react-dom", "@tanstack/react-query"}, (
        f"frontend/package.json grew a dependency the costs page does not "
        f"need — no charting library (filing picture 5): {sorted(deps)}"
    )