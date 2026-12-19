import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";

// The composition root of the page (docs/09 Stack: TanStack Query for the
// reads). The client carries library defaults — the skeleton sets none of its
// own. The refetch cadence is the live board's (KBN-82): the SSE feed
// invalidates the board query on every frame (docs/08: "update without
// polling"), so no interval is set here.
const client = new QueryClient();

const root = document.getElementById("root");
if (!root) {
  // Loud, never silent: the shell this app mounts into is index.html's.
  throw new Error("index.html carries no #root");
}

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>
  </StrictMode>,
);