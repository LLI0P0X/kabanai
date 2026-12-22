// The action layer (KBN-85, docs/08's action list): the five human write
// doors — the drag's `move_stage`, the human claim, the `needs_human`
// flag/unflag, the subtask mint behind the split editor, and the branch
// report behind the mark-merged form — plus the skills library's two write
// doors (KBN-87's, reached from the Skills page, KBN-88): the create form's
// POST and the editor's PUT save, the one write door that is not a POST
// (which is why the door helper below is method-aware) — plus the Agents
// page's three human doors (KBN-91's, docs/08 Agents: "pause (excluded from
// `next_task`), rotate token"): pause, resume and rotate-token, all POST,
// bodyless — the ask is the path and the bearer. Plus the login door
// (docs/08 Auth, KBN-96): `POST /auth/login` — the prompt screen's way in,
// and the one door here that carries no bearer, because it mints the session.
//
// The page holds no rule of its own (docs/09 boundary, docs/06 "Two doors,
// one service layer"): every call produces exactly the door's ask body — the
// closed ask models' shapes measured at KBN-83 and pinned by
// `tests/test_ui_actions.py` against the backend's own models — and every
// refusal rides `refusalFrom`'s `BoardRefusal` with the service's code,
// `legal` set and message unchanged. The UI never truncates: an over-cap
// reason is the service's `BUDGET` refusal rendered, never a client-side cut
// (filing picture 1).
//
// The write verbs live here and only here. The page modules (Board,
// CardDetail) call these functions and hold no `fetch` of their own, so
// KBN-84's no-write-door pin on `CardDetail.tsx`/`api.ts` keeps describing
// what it describes — the display-only Config tab — while the actions
// docs/08 names ride their own module.
//
// The success bodies are the tools' own compact bodies, answered by the
// doors KBN-83 built (the move/flag/subtask answers are `cards`' own, the
// claim answer `attempts`' own, the report answer `gitops`' own); they land
// in the page as-is, never re-shaped here.

import { authHeaders, BoardRefusal, refusalFrom, type AcceptanceItem } from "./api";

// ---------------------------------------------------------------------------
// The ask bodies: exactly the closed models' shapes (KBN-83). Each builder
// below returns one object literal whose keys are the model's fields — the
// field the form does not carry is `null`, the model's own default — so
// `tests/test_ui_actions.py` can pin set equality against the backend's
// `model_fields` and an invented or dropped key fails the pin, never the
// door's `extra="forbid"`.
// ---------------------------------------------------------------------------

/** `MoveAsk`'s two fields (cards.router): the drag's ask. */
export interface MoveAskBody {
  to: string;
  reason: string;
}

/** `FlagAsk`'s two keys (cards.router): the toggle carries one direction per
 *  ask — `set` when raising `needs_human`, `clear` when lowering it. */
export interface FlagAskBody {
  set: Record<string, boolean> | null;
  clear: string[] | null;
}

/** `SubtaskAsk`'s fields (cards.router): the split editor's ask. */
export interface SubtaskAskBody {
  title_en: string;
  description_en: string;
  priority: number;
  domain: string;
  acceptance: AcceptanceItem[] | null;
}

/** `BranchAsk`'s fields (gitops.router): the mark-merged form's ask. The
 *  form names the state its own name states — `merged` (docs/07-merging: the
 *  manual case); the other states stay at the CLI's `branch report`. */
export interface BranchAskBody {
  branch: string;
  state: string;
  head_sha: string | null;
}

/** `SkillCreateAsk`'s two fields (skills.router): the create form's ask —
 *  the skill's name and its SKILL.md body as raw markdown text. */
export interface SkillCreateAskBody {
  name: string;
  content: string;
}

/** `SkillUpdateAsk`'s one field (skills.router): the editor's ask — the new
 *  content; the name rides the URL, not the body. */
export interface SkillUpdateAskBody {
  content: string;
}

/** The move door's ask: `MoveAsk`'s two fields, exactly. The reason is the
 *  text the human typed, whole — the form never truncates it (filing
 *  picture 1); the service's cap answers `BUDGET` and this layer renders it. */
export function moveAsk(to: string, reason: string): MoveAskBody {
  return { to, reason };
}

/** The flag door's ask: `FlagAsk`'s two keys, the toggle carrying one
 *  direction per ask. Raising is `set`, lowering is `clear`; the direction
 *  not carried is `null`, the model's own default. */
export function flagAsk(raise: boolean): FlagAskBody {
  return { set: raise ? { needs_human: true } : null, clear: raise ? null : ["needs_human"] };
}

/** The subtask door's ask: `SubtaskAsk`'s five fields, exactly. The editor's
 *  acceptance items ride as the list docs/03 declares; an editor with no
 *  acceptance lines carries `null`, the model's default. */
export function subtaskAsk(values: SubtaskEditorValues): SubtaskAskBody {
  return {
    title_en: values.title_en,
    description_en: values.description_en,
    priority: values.priority,
    domain: values.domain,
    acceptance: values.acceptance,
  };
}

/** The mark-merged form's ask: `BranchAsk`'s three fields, exactly. The head
 *  sha the form does not carry is `null`, the model's default (docs/07:127
 *  names the sha as part of the form; the model makes it optional). */
export function branchAsk(branch: string, headSha: string | null): BranchAskBody {
  return { branch, state: "merged", head_sha: headSha };
}

/** The skills create door's ask: `SkillCreateAsk`'s two fields, exactly. The
 *  content is the textarea's text whole — the layer never cuts it, and the
 *  service's own rules (the role gate, the duplicate `CONFLICT`) answer. */
export function skillCreateAsk(name: string, content: string): SkillCreateAskBody {
  return { name, content };
}

/** The skills update door's ask: `SkillUpdateAsk`'s one field, exactly — the
 *  editor's new content, the name already in the path. */
export function skillUpdateAsk(content: string): SkillUpdateAskBody {
  return { content };
}

// ---------------------------------------------------------------------------
// The success bodies: the tools' own compact answers, typed as the doors
// answer them (KBN-83's legs pin the shapes at every door).
// ---------------------------------------------------------------------------

export interface MoveBody {
  key: string;
  stage: string;
}

export interface FlagBody {
  key: string;
  flags: Record<string, unknown>;
}

export interface SubtaskBody {
  key: string;
  stage: string;
}

export interface ClaimBody {
  key: string;
  attempt: string;
  stage: string;
  lease_expires_at: string;
}

export interface BranchBody {
  branch: string;
  status: string;
  head_sha: string | null;
}

/** What both skill write doors answer (KBN-87): the landed row's compact body
 *  — `name`, the incremented `version`, and the `sha` of the content that
 *  landed, the value the page's read re-answers and the wrapper's sync
 *  compares by (docs/05 duty 2, KBN-88's cross-reference leg). */
export interface SkillWriteBody {
  name: string;
  version: number;
  sha: string;
}

/** What the pause and resume doors answer (KBN-91): the addressed agent's
 *  landed status — `actor_id`, the identity the registry row carries, and
 *  `status`, the value that landed (`paused` or `idle`). */
export interface AgentStatusBody {
  actor_id: string;
  status: string;
}

/** What the rotate-token door answers (KBN-91): the established `token issue`
 *  shape — the raw value answered **once** (docs/09-security: agent tokens are
 *  "rotatable from the UI"; the raw exists only in this answer, the old bearer
 *  answers `UNKNOWN_TOKEN` from here on), plus the new row's `id` and the
 *  `scopes` the new bearer carries. */
export interface RotateTokenBody {
  token: string;
  id: string;
  scopes: string[];
}

/** The split editor's values: the four required ask fields plus the
 *  acceptance items the editor's lines became (ids auto-numbered, the
 *  reading recorded on the card — the service validates the shape and
 *  refuses a malformed item, never fixed client-side). */
export interface SubtaskEditorValues {
  title_en: string;
  description_en: string;
  priority: number;
  domain: string;
  acceptance: AcceptanceItem[] | null;
}

// ---------------------------------------------------------------------------
// The calls. One method-aware door helper so no door softens a refusal into a
// generic failure: a non-ok answer is `refusalFrom`'s `BoardRefusal`, the
// service's own code and message and `legal` set unchanged (docs/06). Every
// door above is a POST; the skills update door is a PUT (KBN-88) — the
// helpers below are thin per-method spellings of the one body-building path.
// ---------------------------------------------------------------------------

async function doorCall<T>(
  method: string,
  path: string,
  body: unknown,
  token: string,
): Promise<T> {
  const headers: Record<string, string> = authHeaders(token);
  const init: RequestInit = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetch(path, init);
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  return (await response.json()) as T;
}

async function postDoor<T>(path: string, body: unknown, token: string): Promise<T> {
  return doorCall<T>("POST", path, body, token);
}

async function putDoor<T>(path: string, body: unknown, token: string): Promise<T> {
  return doorCall<T>("PUT", path, body, token);
}

/** The drag between columns (docs/08 Board): `move_stage` at the human door.
 *  The state machine, the level gates and the reason cap are the service's —
 *  an illegal move answers `ILLEGAL_MOVE` with its `legal` set unchanged. */
export async function moveStage(
  key: string,
  to: string,
  reason: string,
  token: string,
): Promise<MoveBody> {
  return postDoor<MoveBody>(
    `/cards/${encodeURIComponent(key)}/move`,
    moveAsk(to, reason),
    token,
  );
}

/** The human claim (docs/08 Card detail): `claim_task` at the human door, no
 *  body — the ask is the path and the bearer. */
export async function claimCard(key: string, token: string): Promise<ClaimBody> {
  return postDoor<ClaimBody>(`/cards/${encodeURIComponent(key)}/claim`, undefined, token);
}

/** The flag/unflag toggle (docs/08 Card detail): `flag_card` at the human
 *  door, one direction per ask. Clearing `needs_human` is human-only — the
 *  service's rule, its refusal rendered unchanged when the bearer is not. */
export async function flagCard(key: string, raise: boolean, token: string): Promise<FlagBody> {
  return postDoor<FlagBody>(`/cards/${encodeURIComponent(key)}/flag`, flagAsk(raise), token);
}

/** The split editor's mint (docs/08 Card detail): `create_subtask` at the
 *  human door — the narrow split reading (filing picture 2): the only
 *  split-shaped verb with a human door; `split_card`'s keep semantics stay at
 *  its own doors. */
export async function mintSubtask(
  key: string,
  values: SubtaskEditorValues,
  token: string,
): Promise<SubtaskBody> {
  return postDoor<SubtaskBody>(
    `/cards/${encodeURIComponent(key)}/subtasks`,
    subtaskAsk(values),
    token,
  );
}

/** The mark-merged form (docs/08 Card detail, 07-merging):
 *  `report_branch_state` at the human door — the human-side writer for merges
 *  done by hand in plain git. The frozen-row refusal on a `done` card's
 *  branch (KBN-79) rides through unchanged, the new-card correction and all. */
export async function reportBranch(
  key: string,
  branch: string,
  headSha: string | null,
  token: string,
): Promise<BranchBody> {
  return postDoor<BranchBody>(
    `/cards/${encodeURIComponent(key)}/branches`,
    branchAsk(branch, headSha),
    token,
  );
}

/** The skills library's create (docs/08 Skills, KBN-87's door): the Skills
 *  page's create form. The role gate, the duplicate `CONFLICT` and version 1
 *  are the service's — a refusal rides through `describeRefusal` unchanged. */
export async function createSkill(
  project: string,
  name: string,
  content: string,
  token: string,
): Promise<SkillWriteBody> {
  return postDoor<SkillWriteBody>(
    `/projects/${encodeURIComponent(project)}/skills`,
    skillCreateAsk(name, content),
    token,
  );
}

/** The skills library's update (docs/08 Skills, KBN-87's door): the editor's
 *  save. PUT — the one write door that is not a POST, which is why the door
 *  helper is method-aware (KBN-88). The version increment and the sha of the
 *  new content are the service's; the answer is what landed. */
export async function updateSkill(
  project: string,
  name: string,
  content: string,
  token: string,
): Promise<SkillWriteBody> {
  return putDoor<SkillWriteBody>(
    `/projects/${encodeURIComponent(project)}/skills/${encodeURIComponent(name)}`,
    skillUpdateAsk(content),
    token,
  );
}

/** The Agents page's pause (docs/08 Agents: "pause (excluded from
 *  `next_task`)", KBN-91's door): bodyless — the ask is the path and the
 *  bearer. The KIND and role gates, the live-lease guard and the status write
 *  are the service's; a refusal (`ROLE_REQUIRED`, `CONFLICT`) rides through
 *  `describeRefusal` unchanged. */
export async function pauseAgent(
  project: string,
  actorId: string,
  token: string,
): Promise<AgentStatusBody> {
  return postDoor<AgentStatusBody>(
    `/projects/${encodeURIComponent(project)}/agents/${encodeURIComponent(actorId)}/pause`,
    undefined,
    token,
  );
}

/** The Agents page's resume — pause's inverse (the status returns to `idle`,
 *  KBN-91): the same bodyless shape; the non-paused refusal (`ILLEGAL_MOVE`)
 *  is the service's and renders unchanged. */
export async function resumeAgent(
  project: string,
  actorId: string,
  token: string,
): Promise<AgentStatusBody> {
  return postDoor<AgentStatusBody>(
    `/projects/${encodeURIComponent(project)}/agents/${encodeURIComponent(actorId)}/resume`,
    undefined,
    token,
  );
}

/** The Agents page's rotate token (docs/08 Agents, docs/09-security,
 *  KBN-91's door): bodyless; the owner power, the revocations and the new
 *  issue are the service's, in one transaction. The answer carries the raw
 *  value once — the page renders it once and holds it nowhere else. */
export async function rotateToken(
  project: string,
  actorId: string,
  token: string,
): Promise<RotateTokenBody> {
  return postDoor<RotateTokenBody>(
    `/projects/${encodeURIComponent(project)}/agents/${encodeURIComponent(actorId)}/rotate-token`,
    undefined,
    token,
  );
}

// ---------------------------------------------------------------------------
// How the page renders an action's refusal: the named code, the message the
// caller can act on, and the `legal` set when the refusal carries one —
// unchanged, never a generic failure (docs/06, KBN-84's BoardRefusal).
// ---------------------------------------------------------------------------

export function describeRefusal(error: unknown): string {
  if (error instanceof BoardRefusal) {
    const legal =
      error.legal !== null && error.legal.length > 0
        ? ` · legal: ${error.legal.join(", ")}`
        : "";
    return `${error.code} — ${error.message}${legal}`;
  }
  return error instanceof Error ? error.message : String(error);
}

// ---------------------------------------------------------------------------
// The login door (docs/08 Auth, KBN-96): `POST /auth/login` — the page's
// prompt screen's way in, and the one door here that carries no bearer,
// because it is the door that mints the session cookie. The ask is the
// backend `LoginAsk`'s shape exactly (pinned against its `model_fields` by
// `tests/test_auth_session.py`); a wrong answer is `BAD_CREDENTIALS` through
// `refusalFrom` — one code for every failure, never naming which half failed.
// ---------------------------------------------------------------------------

/** `LoginAsk`'s two fields (actors.router): the prompt screen's ask. */
export interface LoginAskBody {
  name: string;
  password: string;
}

/** The login answer: the actor the session cookie carries. */
export interface LoginBody {
  actor_id: string;
  name: string;
}

export async function login(name: string, password: string): Promise<LoginBody> {
  const response = await fetch("/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, password } satisfies LoginAskBody),
  });
  if (!response.ok) {
    throw await refusalFrom(response);
  }
  return (await response.json()) as LoginBody;
}