import { useState } from "react";
import { Agents } from "./Agents";
import type { ParsedCard } from "./api";
import { Board } from "./Board";
import { CardDetail } from "./CardDetail";
import { Costs } from "./Costs";
import { Skills } from "./Skills";

// How the skeleton page is given what the read needs (recorded readings, KBN-81):
//
// * The bearer. docs/08 "Auth (schema now, UI later)": API auth is always
//   token-based until M5's login sessions exist, and a single-user deployment
//   runs the UI behind a human provisioned by CLI. So the page holds the token
//   the operator minted (`kabanai token issue`) — pasted once, kept in this
//   browser's storage — and never invents a login of its own.
// * The project. The board is one project's queue (docs/06: an unscoped listing
//   is not a feature these docs designed), and the page is a single screen, so
//   the project arrives as the `?project=` query parameter. There are no deep
//   links for a history fallback to serve (the recorded reading on the mount).
const TOKEN_KEY = "kabanai.token";

function projectFromUrl(): string {
  return new URLSearchParams(window.location.search).get("project") ?? "";
}

function TokenPrompt({ onSave }: { onSave: (token: string) => void }) {
  const [value, setValue] = useState("");
  return (
    <form
      className="prompt"
      onSubmit={(event) => {
        event.preventDefault();
        if (value.trim() !== "") onSave(value.trim());
      }}
    >
      <h1>kabanai board</h1>
      <p>
        The board reads over a token (docs/08: API auth is token-based until
        the M5 login). Paste a bearer minted with <code>kabanai token issue</code>;
        it stays in this browser.
      </p>
      <input
        type="password"
        value={value}
        onChange={(event) => setValue(event.target.value)}
        placeholder="board token"
        aria-label="board token"
      />
      <button type="submit">open board</button>
    </form>
  );
}

function ProjectPrompt({ onOpen }: { onOpen: (project: string) => void }) {
  const [value, setValue] = useState("");
  return (
    <form
      className="prompt"
      onSubmit={(event) => {
        event.preventDefault();
        if (value.trim() !== "") onOpen(value.trim());
      }}
    >
      <h1>kabanai board</h1>
      <p>Name the project to read — the board is one project's queue.</p>
      <input
        value={value}
        onChange={(event) => setValue(event.target.value)}
        placeholder="project name or id"
        aria-label="project"
      />
      <button type="submit">open board</button>
    </form>
  );
}

export function App() {
  const [token, setToken] = useState<string>(() => localStorage.getItem(TOKEN_KEY) ?? "");
  const [project, setProject] = useState<string>(projectFromUrl);
  // The card detail page is client-side view state (the recorded reading on
  // KBN-84, filing picture 6): clicking a board card names it here, "back" clears
  // it, and the URL never changes — so the static mount's no-fallback answer is
  // never exercised by this page. A card belongs to the project it was clicked in,
  // so changing the project clears the selection.
  const [selected, setSelected] = useState<ParsedCard | null>(null);
  // The agents page is the third client-side view (KBN-86, the KBN-85 recorded
  // shape, filing picture 6): the header's nav entry names it here, the URL
  // never changes, and the static mount's no-fallback answer is never exercised
  // by this page either. A URL-borne shape would owe the mount's fallback
  // reading (KBN-81/84's recorded moment); this one deliberately needs none.
  // The skills page is the next view in the same recorded shape (KBN-88, the
  // card's filing picture 6): the nav entry names it, the URL never changes.
  // The costs page is the fourth view in the same recorded shape (KBN-90,
  // filing picture 6): the nav entry names it, the URL never changes.
  const [view, setView] = useState<"board" | "agents" | "skills" | "costs">("board");

  if (token === "") {
    return (
      <TokenPrompt
        onSave={(value) => {
          localStorage.setItem(TOKEN_KEY, value);
          setToken(value);
        }}
      />
    );
  }
  if (project === "") {
    return (
      <ProjectPrompt
        onOpen={(value) => {
          const url = new URL(window.location.href);
          url.searchParams.set("project", value);
          window.history.pushState({}, "", url);
          setProject(value);
        }}
      />
    );
  }

  return (
    <main className="app">
      <header className="app-header">
        <h1>kabanai board</h1>
        <span className="app-project">{project}</span>
        <nav className="app-nav" aria-label="views">
          <button
            type="button"
            className={view === "board" && selected === null ? "nav-on" : undefined}
            onClick={() => {
              setSelected(null);
              setView("board");
            }}
          >
            board
          </button>
          <button
            type="button"
            className={view === "agents" ? "nav-on" : undefined}
            onClick={() => {
              setSelected(null);
              setView("agents");
            }}
          >
            agents
          </button>
          <button
            type="button"
            className={view === "skills" ? "nav-on" : undefined}
            onClick={() => {
              setSelected(null);
              setView("skills");
            }}
          >
            skills
          </button>
          <button
            type="button"
            className={view === "costs" ? "nav-on" : undefined}
            onClick={() => {
              setSelected(null);
              setView("costs");
            }}
          >
            costs
          </button>
        </nav>
        <button
          type="button"
          onClick={() => {
            setSelected(null);
            setView("board");
            setProject("");
          }}
        >
          change project
        </button>
        <button
          type="button"
          onClick={() => {
            localStorage.removeItem(TOKEN_KEY);
            setSelected(null);
            setView("board");
            setToken("");
          }}
        >
          change token
        </button>
      </header>
      {selected !== null ? (
        <CardDetail project={project} token={token} card={selected} onBack={() => setSelected(null)} />
      ) : view === "agents" ? (
        <Agents project={project} token={token} />
      ) : view === "skills" ? (
        <Skills project={project} token={token} />
      ) : view === "costs" ? (
        <Costs project={project} token={token} />
      ) : (
        <Board project={project} token={token} onOpen={setSelected} />
      )}
    </main>
  );
}