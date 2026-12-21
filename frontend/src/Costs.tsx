import { useQuery } from "@tanstack/react-query";
import { BoardRefusal, fetchCosts, type UsageTotals } from "./api";

// The Costs page (docs/08 "Costs (dashboard)"): cost and tokens per project,
// per agent and per card over time, and the top cards by tokens — the
// dashboard's cuts, rendered as the single door (`GET /projects/{ref}/costs`,
// the attempts router — the module that owns `attempts.usage`) answers them.
//
// Navigation (the KBN-85 recorded shape, filing picture 6): the FOURTH
// client-side view. `App`'s header carries the entry, the URL never changes,
// and the page holds no door of its own — every read rides api.ts's fetchCosts
// (the KBN-85 no-door pattern, pinned by tests/test_costs.py).
//
// Numbers and ordering, not charts (filing picture 5): the frontend's deps
// stay react/react-dom and @tanstack/react-query — no charting library, no
// new dependency. The per-card list arrives in the read's own tokens order
// (input + output descending — the top-cards ordering docs/08 names, the head
// of the list the re-spec candidates), and the page re-shapes nothing, slices
// no limit of its own and grows no vocabulary: the day keys, the card keys and
// the actor names are the read's own values, rendered as they answer them.

/** Renders a read's failure the way the board does: a named code when the
 *  board refused, the message otherwise — never a generic failure (docs/06).
 *  The same shape the Agents page's and Skills page's `ReadError` render
 *  (duplicated per page, the way each page module holds its own rendering). */
function ReadError({ error }: { error: unknown }) {
  const named =
    error instanceof BoardRefusal
      ? `${error.code} — ${error.message}`
      : error instanceof Error
        ? error.message
        : String(error);
  return <p className="board-error">The read failed: {named}</p>;
}

/** One cut's two sum cells (docs/08's wording: tokens in/out and cost),
 *  rendered the way the Agents page's stats panel renders its tokens and
 *  cost — the page builds no figure of its own. */
function SumCells({ sums }: { sums: UsageTotals }) {
  return (
    <>
      <td>
        {sums.input_tokens} in / {sums.output_tokens} out
      </td>
      <td>${sums.cost_usd}</td>
    </>
  );
}

export function Costs({ project, token }: { project: string; token: string }) {
  const costs = useQuery({
    queryKey: ["costs", project],
    queryFn: () => fetchCosts(project, token),
  });

  if (costs.isPending) {
    return <p className="board-state">Reading the costs of {project}…</p>;
  }
  if (costs.isError) {
    return <ReadError error={costs.error} />;
  }
  const data = costs.data;

  return (
    <div className="costs">
      <section className="cost-cut" aria-label="project totals">
        <h2>project</h2>
        <dl className="cost-facts">
          <dt>tokens</dt>
          <dd>
            {data.totals.input_tokens} in / {data.totals.output_tokens} out
          </dd>
          <dt>cost</dt>
          <dd>${data.totals.cost_usd}</dd>
        </dl>
      </section>
      <section className="cost-cut" aria-label="cost per agent">
        <h2>per agent</h2>
        <table className="cost-table">
          <thead>
            <tr>
              <th>agent</th>
              <th>tokens</th>
              <th>cost</th>
            </tr>
          </thead>
          <tbody>
            {data.agents.length === 0 && (
              <tr>
                <td colSpan={3} className="spec-empty">
                  no attempts in this project
                </td>
              </tr>
            )}
            {data.agents.map((row) => (
              <tr key={row.actor_id}>
                <td>{row.name}</td>
                <SumCells sums={row} />
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section className="cost-cut" aria-label="cost per card, top cards by tokens">
        <h2 title="the read's own order: input + output tokens descending — the head of the list is the re-spec candidates (docs/08)">
          top cards by tokens
        </h2>
        <table className="cost-table">
          <thead>
            <tr>
              <th>card</th>
              <th>tokens</th>
              <th>cost</th>
            </tr>
          </thead>
          <tbody>
            {data.cards.length === 0 && (
              <tr>
                <td colSpan={3} className="spec-empty">
                  no cards attempted in this project
                </td>
              </tr>
            )}
            {data.cards.map((row) => (
              <tr key={row.card}>
                <td>
                  <code className="cost-card" title="the card's key — the board's own vocabulary">
                    {row.card}
                  </code>
                </td>
                <SumCells sums={row} />
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section className="cost-cut" aria-label="cost over time">
        <h2>over time</h2>
        <table className="cost-table">
          <thead>
            <tr>
              <th>day</th>
              <th>tokens</th>
              <th>cost</th>
            </tr>
          </thead>
          <tbody>
            {data.by_day.length === 0 && (
              <tr>
                <td colSpan={3} className="spec-empty">
                  no attempts in this project
                </td>
              </tr>
            )}
            {data.by_day.map((row) => (
              <tr key={row.day}>
                <td title="the UTC day of the attempt's started_at — the always-present stamp">
                  {row.day}
                </td>
                <SumCells sums={row} />
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}