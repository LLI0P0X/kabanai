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
 *  what the caller acts on, so the page shows it rather than a generic failure. */
export class BoardRefusal extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "BoardRefusal";
    this.code = code;
  }
}

export async function fetchBoard(ref: string, token: string): Promise<ParsedCard[]> {
  const response = await fetch(`/projects/${encodeURIComponent(ref)}/cards`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.ok) {
    // A refusal rides its status with the board's named code and a body the
    // caller can act on (docs/06-conventions). A failure that is not a refusal
    // still names itself — the HTTP status it actually got, never a made-up code.
    const body = (await response.json().catch(() => null)) as
      | { error?: { code?: string; message?: string } }
      | null;
    const refused = body?.error;
    throw new BoardRefusal(
      refused?.code ?? `HTTP_${response.status}`,
      refused?.message ?? response.statusText,
    );
  }
  const rows = (await response.json()) as CardProjection[];
  return rows.map((row) => ({
    ...row,
    labels: JSON.parse(row.labels) as string[],
    flags: JSON.parse(row.flags) as Record<string, unknown>,
  }));
}