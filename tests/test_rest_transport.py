"""docs/06 amendment: the REST surface is read-only at M0/M1.

Writes ride the CLI (a human by hand) and MCP tools (an agent by token) until M3
gives the web UI a login; GET is all this surface offers. What these tests pin is
that every route is a thin transport over the same service layer the CLI uses:
the refusals below are the services' own codes, rendered once by the app, and a
token scoped to one project cannot read another project's board.
"""

import asyncio

from fastapi.testclient import TestClient
from kabanai.core.db import readonly
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.modules.cards.service import find_card


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, so its door is its own too.

    docs/09 builds one MCP door per server instance, and the door's session manager
    `run()` is one-shot per door: a test that entered a server's lifespan cannot enter
    another test's over the same door. These tests start servers, so each asks for a
    fresh pair instead of reusing the module instance `kabanai.main` carries for uvicorn.
    """

    application, _door = create_app()
    return TestClient(application)


def test_reads_answer_with_the_boards_own_names(played) -> None:
    """Every module's GET answers, and the shape carries ids the CLI handed out."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    with served() as client:
        projects = client.get("/projects", headers=bearer(tokens["kaban"])).json()
        assert {row["name"] for row in projects} == {"kaban", "kild"}
        assert len({row["id"] for row in projects}) == len(projects)

        one = client.get("/projects/kaban", headers=bearer(tokens["kaban"])).json()
        assert one["prefix"] == "KBN"

        settings = client.get("/projects/kaban/settings", headers=bearer(tokens["kaban"])).json()
        assert settings["git"]["branch_prefix"] == "kaban"
        assert settings["limits"]["card_payload_tokens"] == 1200

        whoami = client.get("/whoami", headers=bearer(tokens["kild"])).json()
        assert whoami["name"] == "pavel" and whoami["kind"] == "human"

        cards = client.get("/projects/kaban/cards", headers=bearer(tokens["kaban"])).json()
        assert [row["key"] for row in cards] == ["KBN-1"]

        card = client.get("/cards/KBN-1", headers=bearer(tokens["kaban"])).json()
        assert card["key"] == "KBN-1" and "comments" not in card

        assert client.get("/cards/KBN-1/attempts", headers=bearer(tokens["kaban"])).json() == []
        assert client.get("/cards/KBN-1/branches", headers=bearer(tokens["kaban"])).json() == []


def test_a_refusal_carries_the_service_code_and_the_docs06_body(played) -> None:
    """No route softens a check: same code, same shape, same status, every path."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    with served() as client:
        table = (
            ("/cards/KLD-1", tokens["kaban"], "SCOPE_DENIED"),
            ("/projects/kild/cards", tokens["kaban"], "SCOPE_DENIED"),
            ("/projects", "not-a-token", "UNKNOWN_TOKEN"),
            ("/cards/NOPE", tokens["kaban"], "UNKNOWN_CARD"),
            ("/attempts/nope", tokens["kaban"], "UNKNOWN_ATTEMPT"),
            ("/projects/nope/settings", tokens["kaban"], "UNKNOWN_PROJECT"),
        )
        for path, token, code in table:
            found = client.get(path, headers=bearer(token))
            assert found.status_code == REFUSAL_STATUS
            body = found.json()
            assert set(body) == {"error"}
            assert body["error"]["code"] == code
            assert set(body["error"]) <= {"code", "message", "legal", "details"}

        not_bearer = client.get("/projects", headers={"Authorization": "Basic abc"})
        assert not_bearer.status_code == REFUSAL_STATUS
        assert not_bearer.json()["error"]["code"] == "UNKNOWN_TOKEN"


def test_the_audit_feed_pages_by_cursor(played) -> None:
    """`after` is the events-id cursor docs/03 names: no row lost, none repeated."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    with served() as client:
        rows = client.get("/projects/kaban/events", headers=bearer(tokens["kaban"])).json()
        assert [row["id"] for row in rows] == sorted({row["id"] for row in rows})
        assert len(rows) >= 4
        page = client.get(
            "/projects/kaban/events",
            params={"after": rows[1]["id"], "limit": 2},
            headers=bearer(tokens["kaban"]),
        ).json()
        expected = [row["id"] for row in rows if row["id"] > rows[1]["id"]][:2]
        assert [row["id"] for row in page] == expected


def test_one_service_layer_behind_both_doors(played) -> None:
    """The row on the wire is exactly the row the cards service produced."""

    async def over_service() -> dict[str, object]:
        async with readonly() as conn:
            return (await find_card(conn, "KBN-1")).model_dump(mode="json")

    def over_wire() -> dict[str, object]:
        with served() as client:
            return client.get("/cards/KBN-1", headers=bearer(played["tokens"]["kaban"])).json()

    assert over_wire() == asyncio.run(over_service()), "the transport reshaped the row"
