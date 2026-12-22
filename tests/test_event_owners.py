"""Event ownership is a contract the code enforces, not a comment that hopes.

docs/09 splits `events.py` per module, and `events.types` registers every name
with its owner and payload shape. The bus refuses a module emitting another
module's type and validates every payload before the row lands, so an event
consumer can rely on the shape and a module cannot quietly invent events.
"""

import importlib

import pytest
from kabanai.core.db import readonly, transaction
from kabanai.events.bus import feed, publish
from kabanai.events.types import EVENT_OWNERS, EVENT_PAYLOADS
from pydantic import ValidationError

#: Modules that exist. `reviews` joined the built list with M2's first card
#: (KBN-73) — the module the ownership table always named, and the one the tree
#: did not have until then — `skills` joined with M4's first card (KBN-87), the
#: library the roadmap names, and `jobs` with M5's board-side card (KBN-93):
#: the owner the `job.*` registrations always waited for, whose consumer (the
#: external translation service, KBN-94) is still unbuilt.
BUILT_MODULES = (
    "projects",
    "actors",
    "cards",
    "gitops",
    "attempts",
    "reviews",
    "skills",
    "jobs",
)
NOT_BUILT_MODULES: tuple[str, ...] = ()


def events_of(name: str) -> tuple[str, frozenset[str]]:
    """The `MODULE` / `EMITS` pair a module's own `events.py` declares."""

    module = importlib.import_module(f"kabanai.modules.{name}.events")
    return module.MODULE, module.EMITS


def test_owners_split_every_event_name() -> None:
    assert set(EVENT_OWNERS.values()) == {*BUILT_MODULES, *NOT_BUILT_MODULES}
    assert set(EVENT_PAYLOADS) == set(EVENT_OWNERS), "an event without a payload model"


def test_each_module_emits_exactly_its_half() -> None:
    declared: set[str] = set()
    for name in BUILT_MODULES:
        owner, emits = events_of(name)
        assert owner == name, f"{name}/events.py claims to be {owner}"
        owned = {event for event, claim in EVENT_OWNERS.items() if claim == name}
        assert set(emits) == owned, (
            f"{name} declares {sorted(set(emits) ^ owned)} outside its ownership"
        )
        declared |= set(emits)
    assert declared == set(EVENT_OWNERS) - {
        event for event, claim in EVENT_OWNERS.items() if claim in NOT_BUILT_MODULES
    }


def test_the_future_owners_have_no_module_yet() -> None:
    """No owner is unbuilt any more: `jobs` joined the built list with KBN-93
    (after `reviews` at KBN-73 and `skills` at KBN-87), so the list is empty
    and the guard stands for the next owner a milestone registers ahead of its
    code."""

    from pathlib import Path

    modules = Path(__file__).resolve().parents[1] / "backend" / "kabanai" / "modules"
    for name in NOT_BUILT_MODULES:
        assert not (modules / name).is_dir(), f"{name} was built ahead of its milestone"


async def test_the_bus_refuses_a_foreign_event_type(board) -> None:
    """A cards module emitting `attempt.expired` is a defect the bus refuses."""

    async with readonly() as conn:
        with pytest.raises(ValueError) as failure:
            await publish(
                conn,
                module="cards",
                type="attempt.expired",
                project_id="project-1",
                payload={"lease_expires_at": "2026-01-01T00:00:00"},
            )
    assert "belongs to module attempts, not cards" in str(failure.value)


async def test_the_bus_validates_every_payload(board) -> None:
    """A payload that does not match the registered model never reaches a row."""

    async with readonly() as conn:
        with pytest.raises(ValidationError) as failure:
            await publish(
                conn,
                module="cards",
                type="card.created",
                project_id="project-1",
                payload={"key": "KBN-1"},
            )
    assert "number" in str(failure.value)


async def test_a_owned_event_lands_with_its_parsed_payload(board) -> None:
    """The happy path: the row round-trips with the payload parsed back."""

    async with transaction() as conn:
        await publish(
            conn,
            module="cards",
            type="comment.added",
            project_id="project-1",
            card_id="card-1",
            actor_id="actor-1",
            payload={"text": "one transaction, one audit row"},
        )
    async with readonly() as conn:
        rows = await feed(conn, project_id="project-1")
    assert [row.id for row in rows] == [1], "ids come from the bus, not from AUTOINCREMENT"
    assert rows[0].payload == {"text": "one transaction, one audit row"}
    assert rows[0].card_id == "card-1" and rows[0].actor_id == "actor-1"
    assert rows[0].created_at, "the row carries the moment it was written"
