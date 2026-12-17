import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { BoardRefusal, fetchBoard, type ParsedCard } from "./api";
import { STAGE_ORDER } from "./stages";

// The card fields docs/08 names that this projection carries: key, title,
// priority, the `min_level` chip, the flags (`needs_human`, `risk`,
// `suggest_split` — docs/04) and the special labels (`risky`, `spike` —
// docs/04: labels, not flags). What the projection does not carry yet — the
// title's translation freshness, the blocker count, the branch-staleness badge,
// the live lease, the needs-human overlay — is KBN-82's live board; drag and
// the other actions are KBN-83/85. This page is read-only.
const FLAG_KEYS = ["needs_human", "risk", "suggest_split"] as const;
const SPECIAL_LABELS = ["risky", "spike"] as const;

function CardView({ card }: { card: ParsedCard }) {
  const flagsOn = FLAG_KEYS.filter((name) => Boolean(card.flags[name]));
  const labelsOn = SPECIAL_LABELS.filter((name) => card.labels.includes(name));
  return (
    <article className="card">
      <header>
        <strong className="card-key">{card.key}</strong>
        <span className="card-priority">P{card.priority}</span>
        <span className="card-min-level">min L{card.min_level}</span>
      </header>
      {/* The title renders `title_en` plainly: the freshness logic and the
          "stale translation" badge are KBN-82 (docs/08). */}
      <p className="card-title">{card.title_en}</p>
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
      </footer>
    </article>
  );
}

export function Board({ project, token }: { project: string; token: string }) {
  // The swimlane toggle (docs/08: "Swimlane toggle by `domain`"): one lane per
  // domain the read carries, plus "all". Lanes are derived from the data — the
  // skeleton keeps no domain registry of its own.
  const [lane, setLane] = useState<string | null>(null);
  const query = useQuery({
    queryKey: ["cards", project],
    queryFn: () => fetchBoard(project, token),
  });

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
  const visible = lane === null ? rows : rows.filter((row) => row.domain === lane);

  return (
    <div className="board">
      <nav className="lanes" aria-label="domain swimlanes">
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
      </nav>
      <div className="columns">
        {STAGE_ORDER.map((stage) => (
          <section key={stage} className="column">
            <h2 className="column-stage">{stage}</h2>
            {visible
              .filter((card) => card.stage === stage)
              .map((card) => (
                <CardView key={card.key} card={card} />
              ))}
          </section>
        ))}
      </div>
    </div>
  );
}