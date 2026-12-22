// The board page consumes the existing REST projection: `GET /projects/{ref}/cards`
// (docs/06 `list_cards`' human-side sibling, docs/08 Board). The route is spelled
// here once, so the page and the backend cannot drift apart unnoticed —
// `tests/test_ui_skeleton.py` pins this reference too.
//
// The projection carries the docs/03 `cards` row as text: `labels` and `flags`
// are JSON strings. The parse happens here, at the read: a row whose text will
// not parse fails the whole read, never contributes silently empty chips — the
// same loudness the board's own scan reads give a damaged column (docs/06
// `list_cards`, KBN-50).

/** The live lease a card carries while one is live (docs/08 Board: "a live
 *  lease indicator (who works, TTL countdown)"). The projection reads it off
 *  the card's live attempt row — `status='leased' AND lease_expires_at > now`
 *  (docs/03-notes) — not the `assignee_actor_id` mirror: docs/03:104 names the
 *  mirror "UI convenience only", and the countdown needs a TTL the mirror
 *  does not carry (KBN-82's recorded reading). */
export interface LeaseInfo {
  actor_id: string;
  actor_name: string;
  /** ISO-8601 UTC stamp with microseconds and an explicit +00:00 offset
   *  (docs/03-notes): lexicographic order is chronological order. */
  lease_expires_at: string;
}

/** The display-only translation state (docs/08 Board, docs/10 M3 —
 *  `translation.mode=off` stays fine). `title` is the up-to-date translation
 *  in the viewer's language when one exists, else null — the page then renders
 *  `title_en`. `stale` marks a translation that exists but can no longer be
 *  verified against the canonical hash; a card that was never translated is
 *  not stale, it simply has nothing to badge (KBN-82's recorded reading). */
export interface TranslationInfo {
  stale: boolean;
  title: string | null;
}

export interface CardProjection {
  key: string;
  stage: string;
  priority: number;
  min_level: number;
  domain: string;
  /** JSON array of label strings (docs/03 `cards.labels`). */
  labels: string;
  /** JSON object of flag name → value (docs/03 `cards.flags`). */
  flags: string;
  title_en: string;
  /** Open `blocked_by` edges — edges to cards that are not `done` (docs/06,
   *  docs/04): the count docs/08 names "the blocker count". */
  blocker_count: number;
  /** The card's live lease, or null when none is live. */
  lease: LeaseInfo | null;
  /** The docs/08 branch-staleness badge: the reported branch state is older
   *  than the card's last attempt (07-layout — report-only git state). */
  branch_stale: boolean;
  translation: TranslationInfo;
}

/** One projection row with its two JSON columns parsed: what the page renders. */
export interface ParsedCard extends Omit<CardProjection, "labels" | "flags"> {
  labels: string[];
  flags: Record<string, unknown>;
}

/** A refusal the board answered, carrying its named code (docs/06): the code is
 *  what the caller acts on, so the page shows it rather than a generic failure.
 *  The `legal` set rides along when the refusal carries one (KBN-85): the
 *  illegal-move refusal renders its legal set unchanged, and the set is part of
 *  the body the caller acts on — never a UI-invented one. */
export class BoardRefusal extends Error {
  readonly code: string;
  /** The legal set the service's refusal carries, or null when the code has none. */
  readonly legal: string[] | null;

  constructor(code: string, message: string, legal: string[] | null = null) {
    super(message);
    this.name = "BoardRefusal";
    this.code = code;
    this.legal = legal;
  }
}

/** The refusal a non-ok answer carries: its named code and a message the caller
 *  can act on (docs/06-conventions). A failure that is not a refusal still names
 *  itself — the HTTP status it actually got, never a made-up code. One helper for
 *  every answer the page takes — reads and the action layer's writes alike
 *  (KBN-85), so no route and no door softens a check into a generic failure. */
export async function refusalFrom(response: Response): Promise<BoardRefusal> {
  const body = (await response.json().catch(() => null)) as
    | { error?: { code?: string; message?: string; legal?: string[] } }
    | null;
  const refused = body?.error;
  return new BoardRefusal(
    refused?.code ?? `HTTP_${response.status}`,
    refused?.message ?? response.statusText,
    refused?.legal ?? null,
  );
}

/** The auth header the page carries (docs/08 Auth, KBN-96): the pasted
 *  bearer, or nothing in session mode. The login door's cookie rides the
 *  request automatically (a same-origin fetch sends cookies), and the UI's
 *  REST doors authenticate through it first (`authenticate_ui`), so the
 *  header is optional there and an empty token sends no header at all. One
 *  helper, every fetch — the paste path and the session path cannot drift. */
export function authHeaders(token: string): Record<string, string> {
  return token === "" ? {} : { Authorization: `Bearer ${token}` };
}

export async function fetchBoard(ref: string, token: string): Promise<ParsedCard[]> {
  const response = await fetch(`/projects/${encodeURIComponent(ref)}/cards`, {
    headers: authHeaders(token),
  });
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  const rows = (await response.json()) as CardProjection[];
  return rows.map((row) => ({
    ...row,
    labels: JSON.parse(row.labels) as string[],
    flags: JSON.parse(row.flags) as Record<string, unknown>,
  }));
}

// ---------------------------------------------------------------------------
// The card detail page's reads (KBN-84, docs/08 "Card detail"). The four tabs
// consume the existing reads and nothing else: `GET /cards/{key}` (the spec and
// the config fields), `GET /cards/{key}/attempts` (the debrief timeline) and
// `GET /projects/{ref}/events` (the activity feed, filtered to the card
// client-side — the route carries no card scoping, filing picture 1). No read
// here grows a projection of its own: the detail read answers the row the cards
// service produced (pinned by `tests/test_rest_transport.py`), the attempts read
// answers `attempts.service.history_items`' one caller-facing item, and the feed
// answers `events/bus.py:feed`'s rows.
//
// The parse happens here, at the read, on the KBN-81 precedent: a JSON column
// the page renders (`labels`, `acceptance`) is parsed once, and a row whose text
// will not parse fails the whole read rather than contributing a silently empty
// checklist. Columns the detail page does not render (`flags`, `i18n`,
// `verification`, `context_pointers`) are not parsed here — the board read
// already scans `i18n`, and nothing on this page renders the others.
// ---------------------------------------------------------------------------

/** One acceptance item as docs/03 spells the column: `[{id,text,verify}]`. */
export interface AcceptanceItem {
  id: string;
  text: string;
  verify?: string;
}

/** The card detail read (`GET /cards/{key}`), with the two JSON columns the page
 *  renders parsed. The raw row also carries `flags`, `i18n`, `verification` and
 *  `context_pointers` as text; this page renders none of them (the Spec tab's
 *  translation side-by-side leans on the board projection's per-viewer state,
 *  the recorded reading on KBN-84), so they are not parsed and not typed here. */
export interface CardDetail {
  id: string;
  key: string;
  stage: string;
  priority: number;
  min_level: number;
  domain: string;
  labels: string[];
  title_en: string;
  description_en: string;
  acceptance: AcceptanceItem[];
  canonical_hash: string | null;
  branch: string | null;
  created_at: string;
  updated_at: string;
}

/** The `pointers` object an attempt reported (docs/03): the branch, the commits,
 *  the transcript file and the rest. The copy rule (docs/06 `get_attempts`) means
 *  an object that reported nothing answers `{}`, and one that named two keys
 *  answers those two — so every key is optional here, and the transcript is a
 *  **file path**, never content (docs/05 duty 5: transcripts are files; the UI
 *  links to the path and the tailer is M3+, not this card). */
export interface AttemptPointers {
  branch?: string;
  commits?: string[];
  transcript?: string;
  files?: string[];
  stash?: string[];
}

/** The `usage` object an attempt reported (docs/03): what the run cost. */
export interface AttemptUsage {
  input_tokens?: number;
  output_tokens?: number;
  cost_usd?: number;
  seconds?: number;
}

/** One attempt history item — the nine keys docs/06 `get_attempts` names, exactly
 *  as `attempts.service.history_items` answers them at every door. `actor` is the
 *  actor **id**, not a name (the recorded reading on KBN-84: docs/08's tab
 *  enumerations name no actor name, so the page renders the id the read carries
 *  and grows no read for a name). */
export interface AttemptItem {
  attempt: string;
  actor: string;
  status: string;
  outcome: string | null;
  failure_class: string | null;
  summary: string | null;
  verification_results: Array<{ cmd: string; ok: boolean; output_ref?: string }>;
  pointers: AttemptPointers;
  usage: AttemptUsage;
}

/** One audit/feed row as `events/bus.py:feed` answers it (docs/03): the id is the
 *  `events.id` cursor, oldest first; `card_id` is what the Activity tab filters
 *  on client-side, the route carrying no card scoping. */
export interface FeedRow {
  id: number;
  project_id: string;
  type: string;
  card_id: string | null;
  attempt_id: string | null;
  actor_id: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export async function fetchCard(key: string, token: string): Promise<CardDetail> {
  const response = await fetch(`/cards/${encodeURIComponent(key)}`, {
    headers: authHeaders(token),
  });
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  // The wire row carries the two rendered columns as JSON text; the parsed shape
  // is what the page renders. The row's other columns (flags, i18n, verification,
  // context_pointers) ride along untyped and unrendered — the page reads none of
  // them here (the recorded reading on KBN-84).
  const row = (await response.json()) as Omit<CardDetail, "labels" | "acceptance"> & {
    labels: string;
    acceptance: string;
  };
  return {
    ...row,
    labels: JSON.parse(row.labels) as string[],
    acceptance: JSON.parse(row.acceptance) as AcceptanceItem[],
  };
}

export async function fetchAttempts(key: string, token: string): Promise<AttemptItem[]> {
  const response = await fetch(`/cards/${encodeURIComponent(key)}/attempts`, {
    headers: authHeaders(token),
  });
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  return (await response.json()) as AttemptItem[];
}

/** The project feed, oldest first with the `events.id` cursor (docs/03 indexes).
 *  The Activity tab reads it and filters to one card client-side: the route is
 *  project-scoped and carries no card scoping (filing picture 1), and the
 *  acceptance requires the read from the existing project feed. */
export async function fetchEventFeed(ref: string, token: string): Promise<FeedRow[]> {
  const response = await fetch(`/projects/${encodeURIComponent(ref)}/events`, {
    headers: authHeaders(token),
  });
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  return (await response.json()) as FeedRow[];
}

// ---------------------------------------------------------------------------
// The Agents page's reads (KBN-86, docs/08 "Agents"): the registry and the
// per-agent stats. Two routes, both project-scoped like their REST siblings
// (the KBN-83/85 recorded shape): `GET /projects/{ref}/agents` — the registry,
// the actors module's read-side extension (`actors.service.registry`) — and
// `GET /projects/{ref}/agents/{actor_id}/stats` — the stats, the attempts
// module's (`attempts.service.agent_stats`). The page reads the registry's
// rows and, per selected agent, the stats; no read here grows a projection of
// its own, and every fetch is a GET — the page renders no action (the M4
// deferral is named in the card's comment, not dropped).
// ---------------------------------------------------------------------------

/** One live lease an agent holds (docs/08 Registry: "live lease"), in the
 *  entry shape whoami's `leases[]` answers (docs/06) — the same read
 *  (`attempts.repo.live_for`) feeds both, and the list shape is what that read
 *  answers: an agent under a raised `max_concurrent_attempts` holds several,
 *  and the registry's lease column drops none arbitrarily. */
export interface AgentLease {
  attempt: string;
  card_id: string;
  /** ISO-8601 UTC stamp, the board's one stamp shape (docs/03-notes). */
  lease_expires_at: string;
}

/** One registry row (docs/08 Agents: Registry): status, level per project
 *  (the override read — `project_members.level` when set, else
 *  `agents.level`), model, last seen, live lease. Beside docs/08's five
 *  fields the row carries the agent's identity: `actor_id` — what the stats
 *  route addresses, so the page reads stats by the id the registry answered —
 *  and `name`, how the page says which agent. */
export interface AgentRegistryRow {
  actor_id: string;
  name: string;
  status: string;
  level: number;
  model: string | null;
  last_seen_at: string | null;
  lease: AgentLease[];
}

/** The per-agent stats (docs/08 Agents: "Per-agent stats"): attempts
 *  completed/failed, the failure class histogram, tokens + cost from
 *  `attempts.usage`, and the divergence count docs/07's gate surfaces. The
 *  answer is the service's own — the page renders it and re-shapes nothing. */
export interface AgentStats {
  completed: number;
  failed: number;
  /** The failure class histogram: the classes the agent's rows carry,
   *  counted. A class no row carries is absent, not zero. */
  failure_classes: Record<string, number>;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  divergence: number;
}

export async function fetchRegistry(ref: string, token: string): Promise<AgentRegistryRow[]> {
  const response = await fetch(`/projects/${encodeURIComponent(ref)}/agents`, {
    headers: authHeaders(token),
  });
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  return (await response.json()) as AgentRegistryRow[];
}

export async function fetchAgentStats(
  ref: string,
  actorId: string,
  token: string,
): Promise<AgentStats> {
  const response = await fetch(
    `/projects/${encodeURIComponent(ref)}/agents/${encodeURIComponent(actorId)}/stats`,
    { headers: authHeaders(token) },
  );
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  return (await response.json()) as AgentStats;
}

// ---------------------------------------------------------------------------
// The Skills page's read (KBN-88, docs/08 "Skills"): the library listing. One
// route — `GET /projects/{ref}/skills`, the REST sibling of docs/06's
// `get_skills` — answering from the same `skills.service.read` call in the
// tool's field set, so the page and the wrapper's sync duty read one library
// identically. The route is spelled here once, on the fetchRegistry precedent.
// ---------------------------------------------------------------------------

/** One skills-library row — docs/06 `get_skills`' field set exactly: the
 *  wrapper's sync duty consumes the same five keys (docs/05 duty 2, KBN-78),
 *  and the row's `sha` is what the duty compares by — the value the page
 *  displays beside the content it hashes (KBN-88's cross-reference leg). */
export interface SkillRow {
  name: string;
  version: number;
  content: string;
  sha: string;
  /** null = workspace-shared (docs/03 `skills.project_id` NULL); the page
   *  renders the scope from it — "workspace shared" vs the project's own. */
  project_id: string | null;
}

export async function fetchSkills(ref: string, token: string): Promise<SkillRow[]> {
  const response = await fetch(`/projects/${encodeURIComponent(ref)}/skills`, {
    headers: authHeaders(token),
  });
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  return (await response.json()) as SkillRow[];
}

// ---------------------------------------------------------------------------
// The Costs page's read (KBN-90, docs/08 "Costs"): the dashboard's cuts in one
// body — the single-door family the card records. One route,
// `GET /projects/{ref}/costs`, on the attempts router (the module that owns
// `attempts.usage`, the KBN-86 stats door's placement precedent), answering
// the project totals, the per-agent and per-card cuts and the over-time day
// series. The page renders the numbers and the ordering the read answers —
// no charting library, no new dependency (filing picture 5) — and re-shapes
// nothing: the per-card list arrives in the read's own tokens order.
// ---------------------------------------------------------------------------

/** The three sums docs/08's Costs wording names — cost and tokens — over one
 *  cut: the same keys the per-agent stats sum (the KBN-86 precedent).
 *  `seconds` is not part of the wording and joins no cut. */
export interface UsageTotals {
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

/** One per-agent row: the actor's id and name beside their three sums. The
 *  cut groups every actor the project's attempts name — rows as they stand,
 *  a human's claim is an attempt too (the KBN-86 no-kind-gate precedent) —
 *  in name order, the registry's. */
export interface AgentCost extends UsageTotals {
  actor_id: string;
  name: string;
}

/** One per-card row: the card's key (the vocabulary the board's own refusals
 *  and links use) beside its three sums. The list arrives in the read's own
 *  order — input + output tokens descending, the top-cards ordering docs/08
 *  names — and the head of the list is the re-spec candidates; the page
 *  slices no limit of its own. */
export interface CardCost extends UsageTotals {
  card: string;
}

/** One over-time row: the ISO day (the UTC date prefix of the attempt's
 *  `started_at`, the always-present stamp) beside that day's three sums. */
export interface DayCost extends UsageTotals {
  day: string;
}

/** The dashboard's whole answer — one body, the cuts the page renders. */
export interface CostsDashboard {
  totals: UsageTotals;
  agents: AgentCost[];
  cards: CardCost[];
  by_day: DayCost[];
}

export async function fetchCosts(ref: string, token: string): Promise<CostsDashboard> {
  const response = await fetch(`/projects/${encodeURIComponent(ref)}/costs`, {
    headers: authHeaders(token),
  });
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  return (await response.json()) as CostsDashboard;
}