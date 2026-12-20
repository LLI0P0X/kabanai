import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type DragEvent } from "react";
import { BoardRefusal, fetchBoard, type LeaseInfo, type ParsedCard } from "./api";
import { describeRefusal, moveStage } from "./actions";
import { STAGE_ORDER, type Stage } from "./stages";
import { useBoardFeed } from "./useBoardFeed";

// The card fields docs/08 names that this projection carries: key, title,
// priority, the `min_level` chip, the flags (`needs_human`, `risk`,
// `suggest_split` — docs/04) and the special labels (`risky`, `spike` —
// docs/04: labels, not flags). The live-board extensions (KBN-82) ride the
// same read: the blocker count, the branch-staleness badge, the translation
// state and the live lease indicator — computed server-side by
// `cards.service.board_rows` and rendered here.
//
// The drag between columns (KBN-85, docs/08 Board) rides this page too: a
// draggable card, a drop target per column, and the reason capture
// `move_stage` requires — the capture shape is docs-silent and a recorded
// reading (a small inline form on the board, not `prompt()` and not a dialog
// library: the form must render the refusal's `legal` set inside itself, and
// `prompt()` is browser chrome the page does not own). The other actions
// docs/08 lists are the Card detail's.
const FLAG_KEYS = ["needs_human", "risk", "suggest_split"] as const;
const SPECIAL_LABELS = ["risky", "spike"] as const;

// The countdown's tick. docs/10 M3's done-when says "live lease indicators
// tick": the TTL is a server fact the feed refreshes, the countdown is a
// client timer between those refreshes. docs/09's no-magic-numbers rule names
// the board's operational constants in `core/config.py` — a UI render cadence
// is not one of them (the settings chain is the backend's), so the number is
// named here, once, in the module that owns it (the recorded reading on
// KBN-82, beside `feed.ts`'s reconnect pause).
const TICK_MS = 1000;

// The click-after-drag guard's clear: the next tick, not a cadence. Some
// browsers dispatch a click on the drag source after a drop; the guard is set
// for the duration of the gesture and cleared on the tick after it, so the
// stray click is suppressed and the next genuine click is not. Named here,
// once, in the module that owns it (the KBN-82 precedent for UI constants) —
// no test in this repo can run a browser, so the reading is recorded, not
// proven.
const CLICK_GUARD_CLEAR_MS = 0;

const SECONDS_PER_MINUTE = 60;
const SECONDS_PER_HOUR = 60 * SECONDS_PER_MINUTE;
const SECONDS_PER_DAY = 24 * SECONDS_PER_HOUR;

/** The board's stamps are ISO-8601 UTC with microseconds and an explicit
 *  offset (docs/03-notes). ECMAScript date parsing guarantees milliseconds,
 *  so the fraction is truncated to three digits and every engine reads the
 *  same instant; a stamp that still does not parse reads as spent, and the
 *  feed's next refresh is what corrects it. */
function parseStamp(stamp: string): number {
  const normalized = stamp.replace(/(\.\d{3})\d*/, "$1");
  const parsed = new Date(normalized).getTime();
  return Number.isNaN(parsed) ? 0 : parsed;
}

function formatRemaining(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const days = Math.floor(total / SECONDS_PER_DAY);
  const hours = Math.floor((total % SECONDS_PER_DAY) / SECONDS_PER_HOUR);
  const minutes = Math.floor((total % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE);
  const seconds = total % SECONDS_PER_MINUTE;
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m ${seconds}s`;
}

/** "Who works, TTL countdown" (docs/08 Board): the lease holder's name and
 *  the time left on the lease, ticking every `TICK_MS`. The lease itself is
 *  server truth refreshed by the feed; only the countdown is client-side. A
 *  countdown that reaches zero reads "lease expired" until the feed brings
 *  the next read — the housekeeping sweep's `attempt.expired` is what
 *  removes it (docs/09: the sweep is the closure backstop). */
function LeaseIndicator({ lease }: { lease: LeaseInfo }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, []);
  const remaining = parseStamp(lease.lease_expires_at) - now;
  return (
    <p className="card-lease" title={`lease expires ${lease.lease_expires_at}`}>
      <span className="chip chip-lease">
        {lease.actor_name}
        {remaining > 0 ? ` · ${formatRemaining(remaining)}` : " · lease expired"}
      </span>
    </p>
  );
}

function CardView({
  card,
  onOpen,
  onDragStart,
  onDragEnd,
}: {
  card: ParsedCard;
  onOpen: (card: ParsedCard) => void;
  onDragStart: (card: ParsedCard) => void;
  onDragEnd: () => void;
}) {
  const flagsOn = FLAG_KEYS.filter((name) => Boolean(card.flags[name]));
  const labelsOn = SPECIAL_LABELS.filter((name) => card.labels.includes(name));
  // docs/08: the title renders "in user's `default_lang` when an up-to-date
  // translation exists, else English" — the projection already made that
  // choice per viewer (`translation.title` is the translated title or null),
  // and the badge marks a translation that exists but is no longer verifiable.
  const title = card.translation.title ?? card.title_en;
  return (
    // Clicking a card opens the detail page (KBN-84): client-side view state, the
    // recorded reading on the navigation shape — the URL does not change, so the
    // static mount's no-fallback answer is never exercised by this page. The card
    // is also the drag's source (KBN-85): `draggable`, carrying its key in the
    // drop's dataTransfer; `onOpen` is the board's guard, so a drop's stray click
    // never opens the detail.
    <article
      className="card"
      draggable
      onDragStart={(event) => {
        event.dataTransfer.setData("text/plain", card.key);
        event.dataTransfer.effectAllowed = "move";
        onDragStart(card);
      }}
      onDragEnd={onDragEnd}
      onClick={() => onOpen(card)}
    >
      <header>
        <strong className="card-key">{card.key}</strong>
        <span className="card-priority">P{card.priority}</span>
        <span className="card-min-level">min L{card.min_level}</span>
      </header>
      <p className="card-title">{title}</p>
      {card.lease !== null && <LeaseIndicator lease={card.lease} />}
      <footer className="card-chips">
        {flagsOn.map((name) => (
          <span key={name} className={`chip chip-${name}`}>
            {name === "risk" ? `risk: ${String(card.flags[name])}` : name.replaceAll("_", " ")}
          </span>
        ))}
        {labelsOn.map((name) => (
          <span key={name} className={`chip chip-label-${name}`}>
            {name}
          </span>
        ))}
        {card.blocker_count > 0 && (
          <span className="chip chip-blockers" title="cards this one is blocked by">
            {card.blocker_count} blocker{card.blocker_count === 1 ? "" : "s"}
          </span>
        )}
        {card.branch_stale && (
          <span
            className="chip chip-stale-branch"
            title="the reported branch state is older than the card's last attempt"
          >
            stale branch report
          </span>
        )}
        {card.translation.stale && (
          <span className="chip chip-stale-translation" title="the translation no longer matches the card's English">
            stale translation
          </span>
        )}
      </footer>
    </article>
  );
}

export function Board({
  project,
  token,
  onOpen,
}: {
  project: string;
  token: string;
  onOpen: (card: ParsedCard) => void;
}) {
  // The swimlane toggle (docs/08: "Swimlane toggle by `domain`"): one lane per
  // domain the read carries, plus "all". Lanes are derived from the data — the
  // skeleton keeps no domain registry of its own.
  const [lane, setLane] = useState<string | null>(null);
  // The needs-human overlay (docs/08: "a persistent filter chip — a separate
  // view of escalated cards, not an eighth column"): a toggle beside the
  // lanes, always on the board, filtering the same seven columns to the cards
  // carrying `needs_human`. The recorded reading on KBN-82: "escalated" is
  // the flag (docs/04:52 — clearing it is a human move), the view is the
  // board filtered, and the data leg is the one projection read — it answers
  // every card's flag, blocked or not, so the chip filters client-side and
  // no second read exists.
  const [needsHuman, setNeedsHuman] = useState(false);
  // The drag's pending move (KBN-85): the card key and the column it was
  // dropped on, awaiting the reason `move_stage` requires. Null when no drag
  // is mid-capture.
  const [moveForm, setMoveForm] = useState<{ key: string; to: Stage } | null>(null);
  const [reason, setReason] = useState("");
  const [moveError, setMoveError] = useState<string | null>(null);
  const [moveBusy, setMoveBusy] = useState(false);
  // The click-after-drag guard: set for the duration of a drag gesture, so a
  // drop's stray click on the source never opens the detail.
  const dragGuard = useRef(false);
  const query = useQuery({
    queryKey: ["cards", project],
    queryFn: () => fetchBoard(project, token),
  });
  useBoardFeed(project, token);

  if (query.isPending) {
    return <p className="board-state">Reading the board of {project}…</p>;
  }
  if (query.isError) {
    const error = query.error;
    const named =
      error instanceof BoardRefusal
        ? `${error.code} — ${error.message}`
        : error instanceof Error
          ? error.message
          : String(error);
    return <p className="board-state board-error">The read failed: {named}</p>;
  }

  const rows = query.data;
  const domains = [...new Set(rows.map((row) => row.domain))].sort();
  const visible = rows
    .filter((row) => lane === null || row.domain === lane)
    .filter((row) => !needsHuman || row.flags.needs_human === true);

  const beginDrag = (_card: ParsedCard) => {
    dragGuard.current = true;
  };
  const endDrag = () => {
    window.setTimeout(() => {
      dragGuard.current = false;
    }, CLICK_GUARD_CLEAR_MS);
  };
  const openCard = (card: ParsedCard) => {
    if (dragGuard.current) return; // a drop's stray click, suppressed
    onOpen(card);
  };
  const handleDrop = (stage: Stage) => (event: DragEvent<HTMLElement>) => {
    event.preventDefault();
    const key = event.dataTransfer.getData("text/plain");
    const card = rows.find((row) => row.key === key);
    // A drop on the card's own column is no move; only a drop on another one
    // opens the reason capture.
    if (card === undefined || card.stage === stage) return;
    setMoveError(null);
    setReason("");
    setMoveForm({ key, to: stage });
  };
  const submitMove = async () => {
    if (moveForm === null) return;
    setMoveBusy(true);
    setMoveError(null);
    try {
      // The reason rides as the human typed it, whole — the form never
      // truncates (filing picture 1); an over-cap reason is the service's
      // BUDGET refusal, rendered below. On success the board updates through
      // the feed: the POST lands, the server publishes, the page's own
      // subscription delivers the frame and the invalidation re-reads — no
      // second fetch, no optimistic re-fetch (filing picture 3).
      await moveStage(moveForm.key, moveForm.to, reason, token);
      setMoveForm(null);
      setReason("");
    } catch (error) {
      setMoveError(describeRefusal(error));
    } finally {
      setMoveBusy(false);
    }
  };

  return (
    <div className="board">
      <nav className="lanes" aria-label="board filters">
        <button
          type="button"
          className={lane === null ? "lane lane-on" : "lane"}
          onClick={() => setLane(null)}
        >
          all domains
        </button>
        {domains.map((domain) => (
          <button
            key={domain}
            type="button"
            className={lane === domain ? "lane lane-on" : "lane"}
            onClick={() => setLane(domain)}
          >
            {domain}
          </button>
        ))}
        <button
          type="button"
          className={needsHuman ? "lane lane-on" : "lane"}
          aria-pressed={needsHuman}
          onClick={() => setNeedsHuman((on) => !on)}
        >
          needs human
        </button>
      </nav>
      {moveForm !== null && (
        <form
          className="move-form"
          onSubmit={(event) => {
            event.preventDefault();
            void submitMove();
          }}
        >
          <p className="move-form-prompt">
            move <strong>{moveForm.key}</strong> to <strong>{moveForm.to}</strong> — the reason
            the feed carries
          </p>
          <textarea
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            required
            placeholder="the reason (required — the service caps it; the form never truncates)"
            aria-label="move reason"
          />
          {moveError !== null && <p className="board-error action-error">{moveError}</p>}
          <div className="move-form-buttons">
            <button type="submit" disabled={moveBusy || reason.trim() === ""}>
              move
            </button>
            <button
              type="button"
              onClick={() => {
                setMoveForm(null);
                setMoveError(null);
              }}
            >
              cancel
            </button>
          </div>
        </form>
      )}
      <div className="columns">
        {STAGE_ORDER.map((stage) => (
          <section
            key={stage}
            className="column"
            onDragOver={(event) => event.preventDefault()}
            onDrop={handleDrop(stage)}
          >
            <h2 className="column-stage">{stage}</h2>
            {visible
              .filter((card) => card.stage === stage)
              .map((card) => (
                <CardView
                  key={card.key}
                  card={card}
                  onOpen={openCard}
                  onDragStart={beginDrag}
                  onDragEnd={endDrag}
                />
              ))}
          </section>
        ))}
      </div>
    </div>
  );
}