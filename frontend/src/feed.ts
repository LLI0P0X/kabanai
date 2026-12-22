// The live feed (docs/08 "Live updates", docs/09 Stack): the per-project SSE
// stream `GET /projects/{ref}/events/stream?after=<cursor>`, read with `fetch`
// and a `ReadableStream` rather than native `EventSource` — the recorded
// reading on KBN-82 (filing picture 2): the endpoint carries the bearer on
// an `Authorization` header that `EventSource` cannot set, and a token
// query parameter is refused thinking — a token in a URL lands in access logs
// and proxies. Since KBN-96 the endpoint also answers the login door's
// session cookie, which rides the request either way (docs/08 Auth). The
// page parses the SSE frames itself and reconnects with the
// `events.id` cursor, so a reconnect never re-asks for what it already saw
// (the backend's subscribe-before-backlog + duplicate-drop is what makes that
// safe; `tests/test_sse_outbox.py` and `tests/test_ui_live_board.py` pin it).

import { authHeaders } from "./api";

/** One feed row: the audit row the stream carries, as far as the page reads it.
 *  The id is the cursor (`events.id`); the type is what the board invalidates
 *  on — every row means the board changed, and the read is the truth. */
export interface FeedEvent {
  id: number;
  type: string;
}

export interface FeedOptions {
  ref: string;
  token: string;
  onEvent: (event: FeedEvent) => void;
}

/** The pause between reconnects. docs/09's no-magic-numbers rule names the
 *  board's operational constants in `core/config.py` — a UI render cadence is
 *  not one of them (the settings chain is the backend's), so it is named here,
 *  once, in the module that owns it: the recorded reading on KBN-82. */
const RECONNECT_DELAY_MS = 1000;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Splits stored lines out of the buffer, tolerating every separator the SSE
 *  grammar allows (`\r\n`, `\n`, `\r` — sse-starlette writes `\r\n`). A
 *  trailing `\r` is held back: the next chunk decides whether it pairs into
 *  `\r\n` or terminates the line on its own, which is what keeps a chunk
 *  boundary between the two characters from eating a line. */
function takeLines(buffer: string): { lines: string[]; rest: string } {
  const lines: string[] = [];
  let index = 0;
  while (index < buffer.length) {
    const next = buffer.indexOf("\n", index);
    const cr = buffer.indexOf("\r", index);
    if (next === -1 && cr === -1) break;
    if (next !== -1 && (cr === -1 || cr > next)) {
      lines.push(buffer.slice(index, next));
      index = next + 1;
    } else if (cr === buffer.length - 1) {
      break; // held back: the next chunk pairs it or the stream ends on it
    } else if (buffer[cr + 1] === "\n") {
      lines.push(buffer.slice(index, cr));
      index = cr + 2;
    } else {
      lines.push(buffer.slice(index, cr));
      index = cr + 1;
    }
  }
  return { lines, rest: buffer.slice(index) };
}

/** The one leading space after a field colon is part of the SSE grammar's
 *  optional padding, not of the value (the backend writes `data: {…}`). */
function stripField(line: string, prefix: string): string {
  const value = line.slice(prefix.length);
  return value.startsWith(" ") ? value.slice(1) : value;
}

/** One frame as the page reads it: the row the `data:` lines carry, with the
 *  id the frame's `id:` line stated. A frame the page cannot read — no data,
 *  no id, data that is not the row — is skipped, and the cursor never
 *  advances on it: the reconnect re-asks from the last readable row, so an
 *  unreadable frame costs one re-delivery and loses nothing (the board read
 *  is the truth; the feed is only the invalidation trigger — the recorded
 *  reading on KBN-82). */
function parseFrame(frame: string): FeedEvent | null {
  const data: string[] = [];
  let id: number | null = null;
  for (const line of frame.split("\n")) {
    if (line.startsWith("data:")) {
      data.push(stripField(line, "data:"));
    } else if (line.startsWith("id:")) {
      const stated = Number(stripField(line, "id:"));
      if (Number.isFinite(stated)) id = stated;
    }
    // Any other field (event:, retry:, a comment line) carries no row the
    // page reads: the backend writes one row per frame with the id as cursor.
  }
  if (id === null || data.length === 0) return null;
  try {
    const row = JSON.parse(data.join("\n")) as { id?: unknown; type?: unknown };
    if (typeof row.id !== "number" || typeof row.type !== "string") return null;
    return { id: row.id, type: row.type };
  } catch {
    return null;
  }
}

async function readFrames(
  body: ReadableStream<Uint8Array>,
  options: FeedOptions,
  onCursor: (id: number) => void,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let frame = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break; // a frame still open at end-of-stream is not a completed frame
    buffer += decoder.decode(value, { stream: true });
    const taken = takeLines(buffer);
    buffer = taken.rest;
    for (const line of taken.lines) {
      if (line === "") {
        // The blank line is the SSE grammar's event boundary.
        const event = parseFrame(frame);
        if (event !== null) {
          options.onEvent(event);
          onCursor(event.id);
        }
        frame = "";
      } else {
        frame += (frame === "" ? "" : "\n") + line;
      }
    }
  }
}

/** Subscribes to the project's stream and keeps the subscription: every frame
 *  reaches `onEvent`, the cursor advances past it, and a stream that ends —
 *  a server restart, a dropped connection, a refusal — is re-opened with the
 *  cursor, so what the page already saw is never re-asked. Returns the
 *  unsubscribe the React effect hands back; calling it ends the loop. */
export function subscribeFeed(options: FeedOptions): () => void {
  let cursor = 0; // the last delivered `events.id`; 0 asks the stream from the start
  let stopped = false;
  let controller: AbortController | null = null;

  const run = async (): Promise<void> => {
    while (!stopped) {
      controller = new AbortController();
      try {
        const response = await fetch(
          `/projects/${encodeURIComponent(options.ref)}/events/stream?after=${cursor}`,
          {
            // The paste path's bearer, or nothing in session mode — the
            // login door's cookie rides the request (docs/08 Auth, KBN-96;
            // `authHeaders` is the one spelling of the choice).
            headers: authHeaders(options.token),
            signal: controller.signal,
          },
        );
        if (!response.ok || response.body === null) {
          // A refusal is a named code the page can show, but the feed's job
          // is to stay subscribed: the reconnect re-asks, and the board read
          // behind it answers the refusal with its own code (docs/06).
          throw new Error(`the feed answered ${response.status}`);
        }
        await readFrames(response.body, options, (id) => {
          cursor = Math.max(cursor, id);
        });
      } catch {
        // An abort, a network error or a refused stream: the stop check below
        // ends the loop when the page went away, and the reconnect re-asks
        // from the cursor when it did not.
      }
      if (stopped) break;
      await sleep(RECONNECT_DELAY_MS);
    }
  };
  void run();

  return () => {
    stopped = true;
    controller?.abort();
  };
}