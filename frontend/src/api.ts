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