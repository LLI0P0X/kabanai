import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { BoardRefusal, fetchAgentStats, fetchRegistry, type AgentRegistryRow } from "./api";
import { describeRefusal, pauseAgent, resumeAgent, rotateToken, type RotateTokenBody } from "./actions";

// The Agents page (docs/08 "Agents"): the registry, the per-agent stats and
// the page's human actions — the two reads docs/08 names for this page, plus
// the actions docs/08's Agents section lists: "pause (excluded from
// `next_task`), rotate token" (KBN-91 landed them; docs/10's M4 names "token
// rotation, agent pause").
//
// Navigation (the KBN-85 recorded shape, filing picture 6): the third
// client-side view. `App`'s header carries the entry, the URL never changes,
// and KBN-81's no-fallback static mount is never exercised by this page — a
// URL-borne shape would owe the mount's fallback reading, and this one
// deliberately needs none. The selected agent for the stats panel is the same
// kind of client-side view state the card detail's tabs are: clicking an agent
// names it here, the read is on demand, and the URL does not change.
//
// The actions (KBN-91): every write rides actions.ts — the only write-issuing
// module — through the three doors KBN-91 built (pause, resume, rotate-token,
// all bodyless), and the page holds no door of its own (the KBN-84/85
// no-door pattern extends to the writes: every read is still a GET through
// api.ts, pinned by `tests/test_ui_agents.py`). A refusal renders through
// `describeRefusal` — the named code, the message and the `legal` set
// unchanged — and a landed action re-reads the registry through the page's own
// query key (the Skills page's shape): the status the row renders arrives
// through the read, never through a client-side guess. The rotate answer
// carries the raw token once — the page renders it once (docs/09-security:
// "rotatable from the UI"); the raw value exists nowhere else after the
// answer, and the old bearer no longer authenticates.
//
// The pause/resume button is the registry row's own status rendered (paused →
// resume, anything else → pause) — the page derives no rule from it: whether a
// pause is legal (the live-lease guard) and whether a resume is (the
// non-paused refusal) are the service's, and their refusals render above the
// table unchanged.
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
  const queryClient = useQueryClient();
  // The selected agent for the stats panel: client-side view state (the
  // KBN-85 recorded shape), null when no agent is selected.
  const [selected, setSelected] = useState<string | null>(null);
  // The action state (the Skills page's shape): one busy flag, the refusal
  // rendered through `describeRefusal`, and the rotate answer's raw token
  // held until the next action replaces or clears it.
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [rotated, setRotated] = useState<{ name: string; body: RotateTokenBody } | null>(null);

  const registry = useQuery({
    queryKey: ["agents", project],
    queryFn: () => fetchRegistry(project, token),
  });

  /** The registry re-reads after the page's own action (the Skills page's
   *  shape): the landed status arrives through the read, never through a
   *  client-side guess. */
  const reread = () => {
    void queryClient.invalidateQueries({ queryKey: ["agents", project] });
  };

  /** One action at a time: busy while the door answers, the refusal rendered
   *  unchanged, the registry re-read after a landed action. */
  const act = async (fn: () => Promise<void>) => {
    setBusy(true);
    setActionError(null);
    setRotated(null);
    try {
      await fn();
      reread();
    } catch (writeError) {
      setActionError(describeRefusal(writeError));
    } finally {
      setBusy(false);
    }
  };

  const pause = (row: AgentRegistryRow) =>
    void act(async () => {
      await pauseAgent(project, row.actor_id, token);
    });

  const resume = (row: AgentRegistryRow) =>
    void act(async () => {
      await resumeAgent(project, row.actor_id, token);
    });

  const rotate = (row: AgentRegistryRow) =>
    void act(async () => {
      const body = await rotateToken(project, row.actor_id, token);
      setRotated({ name: row.name, body });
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
            <th>actions</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr>
              <td colSpan={7} className="spec-empty">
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
              <td className="agent-actions">
                {row.status === "paused" ? (
                  <button type="button" disabled={busy} onClick={() => resume(row)}>
                    resume
                  </button>
                ) : (
                  <button type="button" disabled={busy} onClick={() => pause(row)}>
                    pause
                  </button>
                )}{" "}
                <button type="button" disabled={busy} onClick={() => rotate(row)}>
                  rotate token
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {rotated !== null && (
        <p className="action-status">
          rotated <code>{rotated.name}</code>'s token — new bearer{" "}
          <code>{rotated.body.token}</code> (the raw value is answered once; the
          old bearer no longer authenticates)
        </p>
      )}
      {actionError !== null && <p className="board-error">{actionError}</p>}
      {selected !== null && (
        <StatsPanel project={project} token={token} actorId={selected} />
      )}
    </div>
  );
}