// The board's seven columns, in the order docs/02's stage table names them.
// This list is the page's column vocabulary, and it is pinned against the
// backend's own `cards.service.STAGE_ORDER` by `tests/test_ui_skeleton.py`,
// so the two cannot drift apart unnoticed.
export const STAGE_ORDER = [
  "backlog",
  "refinement",
  "ready",
  "in_progress",
  "review_queue",
  "in_review",
  "done",
] as const;

export type Stage = (typeof STAGE_ORDER)[number];