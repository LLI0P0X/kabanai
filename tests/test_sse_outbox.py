"""The event row doubles as the SSE outbox (docs/09), and ids are cursors.

Two halves. The generator's contract: backlog first, then the live bus, with the
cursor dropping the duplicate a subscribe-before-read leaves behind. The
transport: real uvicorn over real HTTP, because an in-process ASGI client buffers
a whole SSE body before it answers — a stream that waits on the bus never returns
to `TestClient` or to `httpx.ASGITransport`, which is why this test spawns a
server instead of importing the app (the dead end, recorded so nobody rediscovers
it).
"""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
from kabanai.events.bus import EventRow
from kabanai.main import _outbox

REPO_ROOT = Path(__file__).resolve().parents[1]
PORT = 8199
BASE = f"http://127.0.0.1:{PORT}"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_the_outbox_is_a_cursor_before_it_is_a_stream() -> None:
    """A row published during the backlog read is delivered once, not twice."""

    backlog = [
        EventRow(id=1, project_id="p", type="card.created", created_at="t1"),
        EventRow(id=2, project_id="p", type="card.moved", created_at="t2"),
    ]
    queue = asyncio.Queue()
    await queue.put(EventRow(id=2, project_id="p", type="card.moved", created_at="t2"))
    await queue.put(EventRow(id=3, project_id="p", type="comment.added", created_at="t3"))

    stream = _outbox(queue, backlog, 0)
    frames = []
    try:
        async for frame in stream:
            frames.append(frame)
            if len(frames) == 3:
                break
    finally:
        await stream.aclose()

    assert [frame.id for frame in frames] == ["1", "2", "3"]
    assert [json.loads(frame.data)["id"] for frame in frames] == [1, 2, 3]
    assert all("\n" not in frame.data for frame in frames), "one row per frame, single-line JSON"
    assert queue.qsize() == 0, "the stream consumed what it was handed"


def test_frames_reach_a_real_client_over_real_http(played) -> None:
    """A live uvicorn answers with frames a browser would have received."""

    board: str = played["board"]  # type: ignore[literal-required]
    token: str = played["tokens"]["kaban"]  # type: ignore[literal-required]
    env = {**os.environ, "KABANAI_DB": board, "PYTHONPATH": f"{REPO_ROOT}/backend"}
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "kabanai.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
            "--log-level",
            "warning",
        ],
        env=env,
        cwd=REPO_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    opened = None
    try:
        for _ in range(60):
            try:
                opened = httpx.get(f"{BASE}/projects", headers=bearer(token), timeout=1)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                time.sleep(0.1)
        assert opened is not None and opened.status_code == 200, "the server never started"

        with httpx.stream(
            "GET",
            f"{BASE}/projects/kaban/events/stream",
            headers=bearer(token),
            timeout=15,
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            rows: list[dict] = []
            cursors: list[int] = []
            for line in response.iter_lines():
                if line.startswith("data:"):
                    rows.append(json.loads(line.removeprefix("data:").strip()))
                elif line.startswith("id: "):
                    cursors.append(int(line.removeprefix("id: ").strip()))
                if len(rows) == 3:
                    break
        assert len(rows) == 3 and len(cursors) == 3
        assert [row["id"] for row in rows] == cursors, "the SSE id is the events cursor"
        assert cursors == sorted(cursors) and len(set(cursors)) == 3
        assert {row["type"] for row in rows} >= {"workspace.created", "project.created"}
    finally:
        server.send_signal(signal.SIGTERM)
        server.wait(timeout=10)
    assert server.stderr is not None, "the server was spawned with a pipe to read"
    log = server.stderr.read()
    assert "Traceback" not in log, f"the server crashed while streaming: {log}"
