import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  BoardRefusal,
  fetchAttempts,
  fetchCard,
  fetchEventFeed,
  type AttemptItem,
  type CardDetail,
  type FeedRow,
  type ParsedCard,
} from "./api";

// The card detail page (docs/08 "Card detail"): the four tabs the doc names, in
// the order it names them. The page is read-only — the actions docs/08 lists
// beside the tabs (claim, flag, lower min_level, split, mark merged, request
// translation refresh) are KBN-85 and the M5 translation service, and the Config
// tab is display-only on this card (the recorded reading, named in its comment).
//
// Navigation (the recorded reading on KBN-84, filing picture 6): client-side view
// state. The board hands the clicked card to `App`, which renders this page in
// its place; "back" returns to the board. The URL does not change, so KBN-81's
// no-fallback static mount owes nothing — a page that needs deep links would owe
// its own fallback reading, and this one deliberately needs none.
//
// Every tab renders from an existing read (the recorded readings on KBN-84):
//
// * **Spec** — `GET /cards/{key}` for the canonical EN column and the acceptance
//   checklist; the translation side-by-side leans on the board projection's
//   per-viewer `translation` state (`{stale, title}`), the server computation
//   `cards.service.board_rows` already makes and the page already holds from the
//   board read it arrived through. The page does not replicate the
//   `src_hash == canonical_hash` comparison client-side (the viewer's
//   `default_lang` is a server fact no read the page makes carries, so a
//   client-side `i18n[lang]` lookup would invent the language) and the detail
//   read grows no server-side translation state (that would move the pin
//   `tests/test_rest_transport.py` sets on the detail row). The translated
//   *description* side-by-side is named as owed to M5's translation-service
//   state — recorded, not invented.
// * **Attempts** — `GET /cards/{key}/attempts`, the debrief timeline docs/08
//   names: outcome, failure class, usage, links to transcript files and
//   commits/branch. Transcripts stay files with pointers (docs/05 duty 5): the
//   tab links to `pointers.transcript`, a path, and builds no tailer.
// * **Activity** — `GET /projects/{ref}/events`, the existing project feed read,
//   filtered to this card client-side (the route carries no card scoping) and
//   rendered oldest first with the `events.id` cursor.
// * **Config** — `GET /cards/{key}` for the fields an owner/maintainer would
//   edit (priority, min_level, domain, labels), display-only: no write door
//   behind it on this card.

/** The four tabs docs/08 names, in the order it names them. This list is the
 *  page's tab vocabulary; `tests/test_ui_card_detail.py` pins it against the
 *  doc's four, so neither side can drift unnoticed. */
export const TABS = ["Spec", "Attempts", "Activity", "Config"] as const;

type Tab = (typeof TABS)[number];

/** Renders a read's failure the way the board does: a named code when the board
 *  refused, the message otherwise — never a generic failure (docs/06). */
function ReadError({ error }: { error: unknown }) {
  const named =
    error instanceof BoardRefusal
      ? `${error.code} — ${error.message}`
      : error instanceof Error
        ? error.message
        : String(error);
  return <p className="board-error">The read failed: {named}</p>;
}

function SpecTab({ card, detail }: { card: ParsedCard; detail: CardDetail }) {
  // The translation side-by-side leans on the board projection's per-viewer state
  // (the recorded reading above): `title` is the up-to-date translation in the
  // viewer's language when one exists, else null and the English renders; `stale`
  // marks a translation that exists but can no longer be verified. The translated
  // description is M5's (named above), so the translation column carries the
  // title and the badge, and the EN column carries title and description.
  const translated = card.translation;
  return (
    <div className="spec">
      <div className="spec-column">
        <h3>canonical (EN)</h3>
        <p className="spec-title">{detail.title_en}</p>
        <p className="spec-description">{detail.description_en}</p>
      </div>
      <div className="spec-column">
        <h3>
          translation
          {translated.stale && (
            <span
              className="chip chip-stale-translation"
              title="the translation no longer matches the card's English"
            >
              stale
            </span>
          )}
        </h3>
        <p className="spec-title">{translated.title ?? <em>no translation</em>}</p>
      </div>
      <div className="spec-acceptance">
        <h3>acceptance</h3>
        {detail.acceptance.length === 0 && <p className="spec-empty">no acceptance items</p>}
        <ol>
          {detail.acceptance.map((item) => (
            <li key={item.id}>
              <span className="acceptance-text">{item.text}</span>
              {item.verify && <code className="acceptance-verify">{item.verify}</code>}
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}

function AttemptView({ item }: { item: AttemptItem }) {
  const { pointers, usage } = item;
  const commits = pointers.commits ?? [];
  return (
    <li className="attempt">
      <header className="attempt-header">
        <code className="attempt-id">{item.attempt}</code>
        <span className={`chip chip-outcome chip-outcome-${item.outcome ?? "none"}`}>
          {item.outcome ?? item.status}
        </span>
        {item.failure_class && (
          <span className="chip chip-failure" title="docs/02 failure class">
            {item.failure_class}
          </span>
        )}
        <span className="attempt-actor" title="actor id (docs/08 names no actor name here)">
          {item.actor}
        </span>
      </header>
      {item.summary && <p className="attempt-summary">{item.summary}</p>}
      <dl className="attempt-facts">
        <dt>usage</dt>
        <dd>
          {usage.input_tokens ?? 0} in / {usage.output_tokens ?? 0} out
          {usage.cost_usd !== undefined && ` · $${usage.cost_usd}`}
          {usage.seconds !== undefined && ` · ${usage.seconds}s`}
        </dd>
        {pointers.branch && (
          <>
            <dt>branch</dt>
            <dd>
              <code>{pointers.branch}</code>
            </dd>
          </>
        )}
        {commits.length > 0 && (
          <>
            <dt>commits</dt>
            <dd>
              {commits.map((sha) => (
                <code key={sha} className="attempt-commit">
                  {sha}
                </code>
              ))}
            </dd>
          </>
        )}
        {pointers.transcript && (
          <>
            <dt>transcript</dt>
            <dd>
              {/* A file path, never content (docs/05 duty 5): the tab links to the
                  path and builds no tailer (M3+, not this card). */}
              <code title="transcript file — not streamed through the board">
                {pointers.transcript}
              </code>
            </dd>
          </>
        )}
      </dl>
    </li>
  );
}

function AttemptsTab({ cardKey, token }: { cardKey: string; token: string }) {
  // The debrief timeline, newest first — the order `attempts.service.history_items`
  // answers (docs/06 `get_attempts`: "newest first"); the tab renders the read's
  // order and reorders nothing client-side.
  const query = useQuery({
    queryKey: ["card-attempts", cardKey],
    queryFn: () => fetchAttempts(cardKey, token),
  });
  if (query.isPending) return <p className="board-state">Reading the attempts…</p>;
  if (query.isError) return <ReadError error={query.error} />;
  const items = query.data;
  if (items.length === 0) return <p className="spec-empty">no attempts yet</p>;
  return (
    <ol className="attempts">
      {items.map((item) => (
        <AttemptView key={item.attempt} item={item} />
      ))}
    </ol>
  );
}

function ActivityTab({ project, token, cardId }: { project: string; token: string; cardId: string }) {
  // The card's event feed from the existing project feed read, filtered to this
  // card client-side (the route carries no card scoping — filing picture 1) and
  // rendered oldest first with the `events.id` cursor. Read on demand: the tab
  // re-reads when shown (TanStack Query's default), and the board's SSE feed is
  // not reused here — that feed invalidates the board query, not this one (the
  // recorded reading on KBN-84, filing picture 7).
  const query = useQuery({
    queryKey: ["card-activity", project, cardId],
    queryFn: () => fetchEventFeed(project, token),
  });
  if (query.isPending) return <p className="board-state">Reading the activity…</p>;
  if (query.isError) return <ReadError error={query.error} />;
  // The feed answers oldest first; filtering preserves that order.
  const rows: FeedRow[] = query.data.filter((row) => row.card_id === cardId);
  if (rows.length === 0) return <p className="spec-empty">no activity for this card</p>;
  return (
    <ol className="activity">
      {rows.map((row) => (
        <li key={row.id} className="activity-row">
          <code className="activity-id" title="events.id — the feed cursor">
            {row.id}
          </code>
          <span className="activity-type">{row.type}</span>
          {row.actor_id && (
            <span className="activity-actor" title="actor id">
              {row.actor_id}
            </span>
          )}
          <span className="activity-at">{row.created_at}</span>
        </li>
      ))}
    </ol>
  );
}

function ConfigTab({ detail }: { detail: CardDetail }) {
  // Display-only on this card (the recorded reading): the fields an
  // owner/maintainer would edit, rendered from the detail read with no write
  // door behind it. The editing, the min_level lowering and the translation
  // refresh request are deferred and named in the card's comment, not dropped
  // silently (docs/10 M3; docs/08 names them as actions, which are KBN-85/M5).
  return (
    <dl className="config">
      <dt>priority</dt>
      <dd>P{detail.priority}</dd>
      <dt>min_level</dt>
      <dd>L{detail.min_level}</dd>
      <dt>domain</dt>
      <dd>{detail.domain}</dd>
      <dt>labels</dt>
      <dd>
        {detail.labels.length === 0
          ? <em>none</em>
          : detail.labels.map((label) => (
              <span key={label} className="chip">
                {label}
              </span>
            ))}
      </dd>
    </dl>
  );
}

export function CardDetail({
  project,
  token,
  card,
  onBack,
}: {
  project: string;
  token: string;
  card: ParsedCard;
  onBack: () => void;
}) {
  const [tab, setTab] = useState<Tab>("Spec");
  const detailQuery = useQuery({
    queryKey: ["card-detail", card.key],
    queryFn: () => fetchCard(card.key, token),
  });

  if (detailQuery.isPending) {
    return <p className="board-state">Reading {card.key}…</p>;
  }
  if (detailQuery.isError) {
    return (
      <div className="detail">
        <button type="button" onClick={onBack}>
          ← back to the board
        </button>
        <ReadError error={detailQuery.error} />
      </div>
    );
  }
  const detail = detailQuery.data;

  return (
    <div className="detail">
      <header className="detail-header">
        <button type="button" onClick={onBack}>
          ← back to the board
        </button>
        <strong className="card-key">{detail.key}</strong>
        <span className="detail-title">{detail.title_en}</span>
        <span className="card-priority">P{detail.priority}</span>
        <span className="card-min-level">min L{detail.min_level}</span>
      </header>
      <nav className="tabs" aria-label="card detail tabs">
        {TABS.map((name) => (
          <button
            key={name}
            type="button"
            className={tab === name ? "tab tab-on" : "tab"}
            aria-pressed={tab === name}
            onClick={() => setTab(name)}
          >
            {name}
          </button>
        ))}
      </nav>
      <section className="tab-body">
        {tab === "Spec" && <SpecTab card={card} detail={detail} />}
        {tab === "Attempts" && <AttemptsTab cardKey={card.key} token={token} />}
        {tab === "Activity" && <ActivityTab project={project} token={token} cardId={detail.id} />}
        {tab === "Config" && <ConfigTab detail={detail} />}
      </section>
    </div>
  );
}