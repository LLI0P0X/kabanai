import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { BoardRefusal, fetchAgentStats, fetchRegistry, type AgentRegistryRow } from "./api";

// The Agents page (docs/08 "Agents"): the registry and the per-agent stats —
// the two reads docs/08 names for this page, and nothing else.
//
// Navigation (the KBN-85 recorded shape, filing picture 6): the third
// client-side view. `App`'s header carries the entry, the URL never changes,
// and KBN-81's no-fallback static mount is never exercised by this page — a
// URL-borne shape would owe the mount's fallback reading, and this one
// deliberately needs none. The selected agent for the stats panel is the same
// kind of client-side view state the card detail's tabs are: clicking an agent
// names it here, the read is on demand, and the URL does not change.
//
// The page renders NO action the milestone does not name: docs/08's Agents
// page lists "pause (excluded from next_task), rotate token" as actions, and
// docs/10's M4 names "token rotation, agent pause" — both deferred, recorded
// in the card's comment, not dropped silently. The skills page, the project
// settings form and the costs dashboard are M4's too. Every fetch this page
// makes is a GET (the KBN-84/85 no-door pins extend here, pinned by
// `tests/test_ui_agents.py`): the registry and the stats are reads, the stats
// selection is navigation, and the page holds no door of its own.
//
// The registry's fields are docs/08's five — status, level per project (the
// override read), model, last seen, live lease — plus the identity the stats
// route addresses (`actor_id`) and the page says the agent by (`name`). The
// stats are the service's own answer rendered as it stands: completed/failed,
// the failure class histogram, tokens + cost, the divergence count docs/07's
// gate surfaces. The page re-shapes nothing and holds no vocabulary of its
// own — the status and failure-class words are the board's, rendered as the
// reads answer them.

/** Renders a read's failure the way the board does: a named code when the
 *  board refused, the message otherwise — never a generic failure (docs/06).
 *  The same shape the detail page's `ReadError` renders (duplicated per page,
 *  the way each page module holds its own rendering). */
function ReadError({ error }: { error: unknown }) {
  const named =
    error instanceof BoardRefusal
      ? `${error.code} — ${error.message}`
      : error instanceof Error
        ? error.message
        : String(error);
  return <p className="board-error">The read failed: {named}</p>;
}

/** The live lease chips (docs/08 Registry: "live lease"): one per lease the
 *  agent holds, the card it leases and the TTL the countdown would read — the
 *  stamp is rendered as the read answers it, and the page builds no countdown
 *  of its own here (the board's indicator ticks; the registry renders the
 *  stamp). */
function LeaseChips({ lease }: { lease: AgentRegistryRow["lease"] }) {
  if (lease.length === 0) return <em>none</em>;
  return (
    <>
      {lease.map((entry) => (
        <span
          key={entry.attempt}
          className="chip chip-lease"
          title={`lease expires ${entry.lease_expires_at}`}
        >
          {entry.card_id}
        </span>
      ))}
    </>
  );
}

/** The per-agent stats panel (docs/08 Agents: "Per-agent stats"), read on
 *  demand for the selected agent: the four facts docs/08 names, rendered as
 *  the service answers them. The divergence count is surfaced as docs/07's
 *  gate names it — the count on the page; "repeated divergence … is a red
 *  flag" names no threshold this build could pin, so the page renders the
 *  count and the human sees the repetition. */
function StatsPanel({
  project,
  token,
  actorId,
}: {
  project: string;
  token: string;
  actorId: string;
}) {
  const stats = useQuery({
    queryKey: ["agent-stats", project, actorId],
    queryFn: () => fetchAgentStats(project, actorId, token),
  });
  if (stats.isPending) return <p className="board-state">Reading the stats…</p>;
  if (stats.isError) return <ReadError error={stats.error} />;
  const s = stats.data;
  const classes = Object.entries(s.failure_classes);
  return (
    <section className="agent-stats" aria-label="agent stats">
      <h2>stats</h2>
      <dl className="agent-stats-facts">
        <dt>completed</dt>
        <dd>{s.completed}</dd>
        <dt>failed</dt>
        <dd>{s.failed}</dd>
        <dt>tokens</dt>
        <dd>
          {s.input_tokens} in / {s.output_tokens} out
        </dd>
        <dt>cost</dt>
        <dd>${s.cost_usd}</dd>
        <dt title="reported-vs-observed verification divergence (docs/07 gate)">
          divergence
        </dt>
        <dd>{s.divergence}</dd>
        {classes.length > 0 && (
          <>
            <dt>failure classes</dt>
            <dd>
              {classes.map(([name, count]) => (
                <span key={name} className="chip chip-failure" title="docs/02 failure class">
                  {name}: {count}
                </span>
              ))}
            </dd>
          </>
        )}
      </dl>
    </section>
  );
}

export function Agents({ project, token }: { project: string; token: string }) {
  // The selected agent for the stats panel: client-side view state (the
  // KBN-85 recorded shape), null when no agent is selected.
  const [selected, setSelected] = useState<string | null>(null);
  const registry = useQuery({
    queryKey: ["agents", project],
    queryFn: () => fetchRegistry(project, token),
  });

  if (registry.isPending) {
    return <p className="board-state">Reading the agents of {project}…</p>;
  }
  if (registry.isError) {
    return <ReadError error={registry.error} />;
  }
  const rows = registry.data;

  return (
    <div className="agents">
      <table className="agent-registry">
        <thead>
          <tr>
            <th>agent</th>
            <th>status</th>
            <th>level</th>
            <th>model</th>
            <th>last seen</th>
            <th>live lease</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr>
              <td colSpan={6} className="spec-empty">
                no agents in this project
              </td>
            </tr>
          )}
          {rows.map((row) => (
            <tr
              key={row.actor_id}
              className={selected === row.actor_id ? "agent-row agent-row-on" : "agent-row"}
            >
              <td>
                <button
                  type="button"
                  className="agent-name"
                  onClick={() => setSelected(selected === row.actor_id ? null : row.actor_id)}
                >
                  {row.name}
                </button>
              </td>
              <td>{row.status}</td>
              <td>L{row.level}</td>
              <td>{row.model ?? <em>none</em>}</td>
              <td>{row.last_seen_at ?? <em>never</em>}</td>
              <td>
                <LeaseChips lease={row.lease} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {selected !== null && (
        <StatsPanel project={project} token={token} actorId={selected} />
      )}
    </div>
  );
}