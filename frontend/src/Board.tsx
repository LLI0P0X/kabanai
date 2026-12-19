import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { BoardRefusal, fetchBoard, type LeaseInfo, type ParsedCard } from "./api";
import { STAGE_ORDER } from "./stages";
import { useBoardFeed } from "./useBoardFeed";

// The card fields docs/08 names that this projection carries: key, title,
// priority, the `min_level` chip, the flags (`needs_human`, `risk`,
// `suggest_split` — docs/04) and the special labels (`risky`, `spike` —
// docs/04: labels, not flags). The live-board extensions (KBN-82) ride the
// same read: the blocker count, the branch-staleness badge, the translation
// state and the live lease indicator — computed server-side by
// `cards.service.board_rows` and rendered here. Drag and the other actions
// are KBN-83/85. This page is read-only.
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

function CardView({ card, onOpen }: { card: ParsedCard; onOpen: (card: ParsedCard) => void }) {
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
    // static mount's no-fallback answer is never exercised by this page.
    <article className="card" onClick={() => onOpen(card)}>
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
      <div className="columns">
        {STAGE_ORDER.map((stage) => (
          <section key={stage} className="column">
            <h2 className="column-stage">{stage}</h2>
            {visible
              .filter((card) => card.stage === stage)
              .map((card) => (
                <CardView key={card.key} card={card} onOpen={onOpen} />
              ))}
          </section>
        ))}
      </div>
    </div>
  );
}