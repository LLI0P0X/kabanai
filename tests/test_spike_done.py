"""KBN-10: the `done` gate reads the ledger, and one label changes what it reads (docs/02, docs/04).

docs/04 names `spike` ("research: the output is a comment or a document, no branch is
expected") and docs/02 then says the gate for such a card reads "no branch row recorded"
rather than "a merged branch recorded". docs/07's rule sits behind both halves of that
sentence: the board never probes a repository, so `merged` is only ever what an actor
**reported**, and the gate reads `card_branches.status`.

Each direction is walked on a real board through the CLI rather than asserted of the
gate, because a card parked at `done` with no branch behind it is the expensive lie this
board can carry (the `done` gate trusts the report, so the report has to be visible in
the read-back):

* a `spike` card the ledger knows nothing about reaches `done`, and `card show` still
  answers `branch: null` — the exemption is the *absence* of a row, not a row that says
  something convenient;
* a `spike` card that **did** register a branch and reported it `open` is refused at
  `done` and stays where it was: the label exempts the branch, not the reporting, so an
  un-merged spike cannot use its label to walk past the ledger;
* the same card then reaches `done` once the actor reports `merged` — the exemption did
  not have to be widened to let it through, the ledger was enough;
* a card without the label and without a ledger row is refused, so the exemption is
  conditioned on the label and not a hole opened in the gate for every card;
* a `merged` report on a branch the card is not worked on does not open `done`, so the
  gate reads the card's own pointer as well as the ledger's state — `cards.branch` is
  docs/03's "primary branch" and docs/07's `link` says it is what `done` checks;
* and both refusals answer `ILLEGAL_MOVE` naming the ledger, the docs/06 contract: a
  refusal the caller can act on, not a silent `done`.

This file is synchronous throughout: the CLI verbs run their own event loop, and `card
show` is one of the read-only verbs, so the read-back needs no `asyncio.run` wrapper.
"""

import json

#: docs/04's label, spelled here so the test names the thing the gate keys on.
SPIKE = "spike"
#: the branch namespace docs/07 gives this project's cards (`git.branch_prefix` + "/" + key);
#: a slug is allowed, so this is a legal name for the ledger rather than one the test bends.
SLUG_SUFFIX = "-spike"


def _walk_to_refinement(call, key: str) -> None:
    """A human shapes the card: `backlog -> refinement`, the first legal move (docs/02)."""

    code, _body, err = call(
        ["card", "move", key, "--to", "refinement", "--actor", "llipox", "--reason", "shaped"]
    )
    assert code == 0, f"the board refused a legal move: {err}"


def _try_done(call, key: str) -> tuple[int, str]:
    """The move the gate is being asked about: (exit code, refusal body or "")."""

    code, _body, err = call(
        ["card", "move", key, "--to", "done", "--actor", "llipox", "--reason", "finished"]
    )
    return code, err


def _show(call, key: str) -> dict:
    """The card as the board's own read-back sees it: stage, labels, flags, branch."""

    code, body, err = call(["card", "show", key])
    assert code == 0, f"the board refused the read: {err}"
    assert isinstance(body, dict)
    return body


def _link(call, key: str, branch: str) -> None:
    """docs/07's `link_branch`: the ledger learns the branch, left at `open`."""

    code, _body, err = call(["branch", "link", key, branch, "--actor", "llipox"])
    assert code == 0, f"the board refused the link: {err}"


def _report(call, key: str, branch: str, state: str) -> None:
    """docs/07's `report_branch_state`: the ledger's state is what the actor says."""

    code, _body, err = call(
        ["branch", "report", key, branch, state, "1a2b3c4", "--actor", "llipox"]
    )
    assert code == 0, f"the board refused the report: {err}"


def test_a_spike_the_ledger_never_heard_of_can_be_done(played, call) -> None:
    """docs/02's exception, in the direction the gate cannot earn for itself."""

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "does the runner wrap need a branch",
            "--label",
            SPIKE,
        ]
    )
    assert code == 0, f"the board refused the spike card: {err}"
    key = str(body["key"])

    _walk_to_refinement(call, key)
    done_code, _err = _try_done(call, key)
    assert done_code == 0, "a spike with no branch row was held to the merged rule"

    card = _show(call, key)
    assert card["stage"] == "done", "the card did not reach done"
    assert card["labels"] == [SPIKE], "a different label carried the exemption"
    assert card["branch"] is None, "something registered a branch to satisfy the gate"
    assert card["flags"] == {}, "the exemption raised a flag instead of letting the move"


def test_a_spike_that_reported_a_branch_is_still_held_to_the_ledger(
    played, call, refusal_code
) -> None:
    """The other half of docs/02's sentence: "no branch row recorded at all".

    A spike that chose to work in a branch is held to the normal rule: docs/07 says
    `merged` is a report, so an `open` report is a fact the gate reads as "not done
    yet" even for a labelled card.
    """

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "spike that grew a branch anyway",
            "--label",
            SPIKE,
        ]
    )
    assert code == 0, f"the board refused the spike card: {err}"
    key = str(body["key"])
    branch = f"kaban/{key}{SLUG_SUFFIX}"

    _walk_to_refinement(call, key)
    _link(call, key, branch)
    _report(call, key, branch, "open")

    done_code, err = _try_done(call, key)
    assert done_code != 0, "an un-merged spike walked past the ledger"
    assert refusal_code(err) == "ILLEGAL_MOVE", "the refusal has no code the caller can act on"
    assert "no merged branch" in json.loads(err)["error"]["message"], (
        "the refusal says something other than what the gate read"
    )

    card = _show(call, key)
    assert card["stage"] == "refinement", "the refusal moved the card anyway"
    assert card["branch"] == branch, "the refusal lost the row the ledger had"
    assert card["labels"] == [SPIKE], "the refusal edited the card it refused"

    _report(call, key, branch, "merged")
    merged_code, _err = _try_done(call, key)
    assert merged_code == 0, (
        "the exemption had to be widened to let a reported merge through: the label exempts"
        " the branch, the ledger carries the reporting"
    )
    assert _show(call, key)["stage"] == "done", "the card answered done without moving"


def test_an_unlabelled_card_the_ledger_never_heard_of_is_refused(
    played, call, refusal_code
) -> None:
    """The exemption is conditioned on the label, not opened for every card.

    Without this direction the previous test proves nothing: a gate that answered
    `done` for anything with no branch row would pass it too.
    """

    _walk_to_refinement(call, "KBN-1")
    done_code, err = _try_done(call, "KBN-1")
    assert done_code != 0, "an unlabelled card reached done on an empty ledger"
    assert refusal_code(err) == "ILLEGAL_MOVE", "the refusal has no code the caller can act on"

    card = _show(call, "KBN-1")
    assert card["stage"] == "refinement", "the refusal moved the card anyway"
    assert card["labels"] == [], "an unlabelled card carried the exemption"


def test_a_merged_report_on_another_branch_does_not_open_done(
    played, call, refusal_code
) -> None:
    """The gate reads the ledger *and* the card's own branch, and both have to agree.

    docs/03 calls `cards.branch` the "primary branch" and docs/07's `link` says it is
    what `done` later checks, so the card's pointer is a second half of the gate: a
    merged report on a secondary branch is a true fact about the ledger that the card
    was not worked in. Reading only the label, or only "some row is merged", would let
    that card through — and that is the lie the `done` gate carries.
    """

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "work landed on the wrong branch",
            "--label",
            SPIKE,
        ]
    )
    assert code == 0, f"the board refused the spike card: {err}"
    key = str(body["key"])
    primary = f"kaban/{key}"
    secondary = f"kaban/{key}{SLUG_SUFFIX}"

    _walk_to_refinement(call, key)
    for branch in (primary, secondary):
        link_code, _link_body, link_err = call(["branch", "link", key, branch, "--actor", "llipox"])
        assert link_code == 0, f"the board refused the link to {branch}: {link_err}"
    assert _show(call, key)["branch"] == primary, "the first link is not the card's branch"

    _report(call, key, secondary, "merged")
    done_code, err = _try_done(call, key)
    assert done_code != 0, (
        "the gate read the merged row of a branch the card is not worked in"
    )
    assert refusal_code(err) == "ILLEGAL_MOVE", "the refusal has no code the caller can act on"
    assert _show(call, key)["stage"] == "refinement", "the refusal moved the card anyway"

    _report(call, key, primary, "merged")
    assert _try_done(call, key)[0] == 0, "the card's own branch was never let through"
    assert _show(call, key)["stage"] == "done", "the card answered done without moving"
