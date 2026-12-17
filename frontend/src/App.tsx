import { useState } from "react";
import { Board } from "./Board";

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
        <button type="button" onClick={() => setProject("")}>
          change project
        </button>
        <button
          type="button"
          onClick={() => {
            localStorage.removeItem(TOKEN_KEY);
            setToken("");
          }}
        >
          change token
        </button>
      </header>
      <Board project={project} token={token} />
    </main>
  );
}