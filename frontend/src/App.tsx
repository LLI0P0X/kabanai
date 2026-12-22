import { useState } from "react";
import { describeRefusal, login } from "./actions";
import { Agents } from "./Agents";
import type { ParsedCard } from "./api";
import { Board } from "./Board";
import { CardDetail } from "./CardDetail";
import { Costs } from "./Costs";
import { Skills } from "./Skills";

// How the skeleton page is given what the read needs (recorded readings, KBN-81,
// amended by KBN-96's login door):
//
// * The credential. docs/08 "Auth" (shaped by KBN-96): the UI's REST doors
//   answer the login door's session cookie alongside the pasted bearer, so the
//   prompt carries both ways in — the login form (name + password,
//   `POST /auth/login`; the cookie rides the browser from there) and the paste
//   form (the bearer minted with `kabanai token issue`, kept in this browser's
//   storage). The single-user path is untouched: a deployment with no password
//   set runs exactly as it did, and the paste form is still here. In session
//   mode the page sends no Authorization header (`authHeaders` in api.ts) —
//   the same-origin fetch carries the cookie. The session state is
//   client-side only: a reload returns to the prompt and logging in again
//   mints a fresh cookie; no "am I logged in" probe route is built.
// * The project. The board is one project's queue (docs/06: an unscoped listing
//   is not a feature these docs designed), and the page is a single screen, so
//   the project arrives as the `?project=` query parameter. There are no deep
//   links for a history fallback to serve (the recorded reading on the mount).
const TOKEN_KEY = "kabanai.token";

function projectFromUrl(): string {
  return new URLSearchParams(window.location.search).get("project") ?? "";
}

// The prompt screen carries both ways in (KBN-96): the login form asks the
// board's own door (`POST /auth/login` through actions.ts — the page holds no
// fetch of its own, the KBN-81 rule) and the paste form keeps the single-user
// bearer path exactly as KBN-81 recorded it. A refused login shows the
// service's named code through `describeRefusal` — BAD_CREDENTIALS names
// neither half (docs/06), so the prompt never claims which one failed.
function AuthPrompt({
  onToken,
  onSession,
}: {
  onToken: (token: string) => void;
  onSession: () => void;
}) {
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [tokenValue, setTokenValue] = useState("");
  const [error, setError] = useState("");
  return (
    <div className="prompt">
      <h1>kabanai board</h1>
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          setError("");
          try {
            await login(name.trim(), password);
            onSession();
          } catch (err) {
            setError(describeRefusal(err));
          }
        }}
      >
        <p>
          Log in with the name and password a human set with{" "}
          <code>kabanai human password</code> (docs/08: the login door).
        </p>
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder="your name"
          aria-label="name"
        />
        <input
          type="password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          placeholder="password"
          aria-label="password"
        />
        <button type="submit">log in</button>
      </form>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (tokenValue.trim() !== "") onToken(tokenValue.trim());
        }}
      >
        <p>
          Or paste a bearer minted with <code>kabanai token issue</code> — the
          single-user path, untouched; it stays in this browser.
        </p>
        <input
          type="password"
          value={tokenValue}
          onChange={(event) => setTokenValue(event.target.value)}
          placeholder="board token"
          aria-label="board token"
        />
        <button type="submit">open board</button>
      </form>
      {error !== "" && <p className="prompt-error">{error}</p>}
    </div>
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
  // The login door's session is client-side state only (KBN-96): logging in
  // mints the cookie in the browser and the page remembers only that a
  // session exists — a reload returns to the prompt and the cookie is simply
  // sent again if the browser still holds it.
  const [session, setSession] = useState(false);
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

  if (token === "" && !session) {
    return (
      <AuthPrompt
        onToken={(value) => {
          localStorage.setItem(TOKEN_KEY, value);
          setToken(value);
        }}
        onSession={() => setSession(true)}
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
            setSession(false);
          }}
        >
          {session ? "sign out" : "change token"}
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