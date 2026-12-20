import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { BoardRefusal, fetchSkills, type SkillRow } from "./api";
import { createSkill, describeRefusal, updateSkill, type SkillWriteBody } from "./actions";

// The Skills page (docs/08 "Skills"): the library listing and the markdown
// editor — the page docs/08's done-when connects here ("editing a skill in the
// UI changes agent behavior on the next attempt"): a save lands the row, and
// the wrapper's sync (docs/05 duty 2, KBN-78) writes .claude/skills/<name>/
// SKILL.md on the next attempt, comparing by the sha the page displays
// (KBN-88's cross-reference leg, pinned by tests/test_ui_skills.py).
//
// Navigation (the KBN-85 recorded shape, filing picture 6): the next
// client-side view. `App`'s header carries the entry, the URL never changes,
// and the page holds no door of its own — every read rides api.ts's fetchSkills
// and every write rides actions.ts, the only write-issuing module, through the
// two doors KBN-87 built (create POST, update PUT). A refusal renders through
// describeRefusal — the named code, the message and the `legal` set unchanged
// (KBN-85's shape, acceptance 3).
//
// The editor is raw markdown text — a textarea, no rendering, no new
// dependency (filing picture 3): the frontend's deps stay react/react-dom and
// @tanstack/react-query, and docs/08's "markdown editor" is satisfied by
// editing the SKILL.md body as text. The listing shows docs/08's fields —
// name, version, sha — plus the scope (docs/03: `project_id` null is
// workspace-shared), rendered from the read's own value. After a save the row
// re-reads (acceptance 1): the page invalidates its own query key, so the
// incremented version and the sha of the landed content arrive through the
// read, never through a client-side guess. No feed subscription is built for
// the page (filing picture 8): the re-read is the page's own, after its own
// save.

/** Renders a read's failure the way the board does: a named code when the
 *  board refused, the message otherwise — never a generic failure (docs/06).
 *  The same shape the Agents page's `ReadError` renders (duplicated per page,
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

/** The scope column (docs/03 `skills.project_id`): null is the workspace-shared
 *  library every project syncs from; an id is the project's own row. Rendered
 *  from the read's value — the page derives no scope of its own. */
function scopeOf(row: SkillRow): string {
  return row.project_id === null ? "workspace shared" : "project";
}

export function Skills({ project, token }: { project: string; token: string }) {
  const queryClient = useQueryClient();
  // The skill the editor is open on: client-side view state (the KBN-85
  // recorded shape), null when no row is selected.
  const [selected, setSelected] = useState<string | null>(null);
  // The editor's text: a draft of the selected row's content, loaded when the
  // row opens and held as the human edits it.
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [landed, setLanded] = useState<SkillWriteBody | null>(null);
  // The create form's two fields (docs/08 Skills: the library's create).
  const [newName, setNewName] = useState("");
  const [newContent, setNewContent] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);

  const skills = useQuery({
    queryKey: ["skills", project],
    queryFn: () => fetchSkills(project, token),
  });

  /** The row re-reads after the page's own save (acceptance 1): invalidating
   *  the page's query key re-reads the library through the same route — the
   *  version incremented, the sha of the landed content — with no second read
   *  path and no feed subscription (filing picture 8). */
  const reread = () => {
    void queryClient.invalidateQueries({ queryKey: ["skills", project] });
  };

  const open = (row: SkillRow) => {
    setSelected(selected === row.name ? null : row.name);
    setDraft(row.content);
    setError(null);
    setLanded(null);
  };

  const save = async () => {
    if (selected === null) return;
    setBusy(true);
    setError(null);
    try {
      setLanded(await updateSkill(project, selected, draft, token));
      reread();
    } catch (writeError) {
      setError(describeRefusal(writeError));
    } finally {
      setBusy(false);
    }
  };

  const create = async () => {
    setBusy(true);
    setCreateError(null);
    try {
      await createSkill(project, newName, newContent, token);
      setNewName("");
      setNewContent("");
      reread();
    } catch (writeError) {
      setCreateError(describeRefusal(writeError));
    } finally {
      setBusy(false);
    }
  };

  if (skills.isPending) {
    return <p className="board-state">Reading the skills of {project}…</p>;
  }
  if (skills.isError) {
    return <ReadError error={skills.error} />;
  }
  const rows = skills.data;

  return (
    <div className="skills">
      <table className="skill-registry">
        <thead>
          <tr>
            <th>name</th>
            <th>version</th>
            <th>sha</th>
            <th>scope</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr>
              <td colSpan={4} className="spec-empty">
                no skills in this library
              </td>
            </tr>
          )}
          {rows.map((row) => (
            <tr
              key={row.name}
              className={selected === row.name ? "skill-row skill-row-on" : "skill-row"}
            >
              <td>
                <button type="button" className="skill-name" onClick={() => open(row)}>
                  {row.name}
                </button>
              </td>
              <td>{row.version}</td>
              <td>
                <code
                  className="skill-sha"
                  title="sha256 of the content — the sha the wrapper's sync compares by"
                >
                  {row.sha}
                </code>
              </td>
              <td>{scopeOf(row)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {selected !== null && (
        <form
          className="skill-editor"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <h2>{selected}</h2>
          <label>
            SKILL.md body (raw markdown text)
            <textarea rows={12} value={draft} onChange={(event) => setDraft(event.target.value)} />
          </label>
          <div className="move-form-buttons">
            <button type="submit" disabled={busy}>
              save
            </button>
          </div>
          {landed !== null && (
            <p className="action-status">
              saved <code>{landed.name}</code> v{landed.version} · sha <code>{landed.sha}</code>
            </p>
          )}
          {error !== null && <p className="board-error">{error}</p>}
        </form>
      )}
      <form
        className="skill-create"
        onSubmit={(event) => {
          event.preventDefault();
          void create();
        }}
      >
        <h2>new skill</h2>
        <label>
          name
          <input value={newName} onChange={(event) => setNewName(event.target.value)} required />
        </label>
        <label>
          SKILL.md body (raw markdown text)
          <textarea
            rows={8}
            value={newContent}
            onChange={(event) => setNewContent(event.target.value)}
          />
        </label>
        <div className="move-form-buttons">
          <button type="submit" disabled={busy}>
            create
          </button>
        </div>
        {createError !== null && <p className="board-error">{createError}</p>}
      </form>
    </div>
  );
}