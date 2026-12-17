import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The backend's dev bind: `uvicorn kabanai.main:app` takes this port by default
// (docs/09: "in dev, Vite proxies API/MCP/SSE to the backend"). A named constant
// here, not a literal scattered through the proxy table below.
const BACKEND = "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  build: {
    // The built assets land where the composition root's `serving.static_dir`
    // default reads them from (docs/09 Stack: "built to static assets and
    // mounted by the backend at /"); `.gitignore` carries `frontend/dist/`.
    outDir: "dist",
  },
  server: {
    proxy: {
      // Every prefix the board's API answers under (docs/06): the REST surface
      // (`/projects…`, `/cards…`, `/whoami`), the MCP door and the authorization
      // companion it registers next to it, and the SSE feed (under `/projects`).
      "/projects": BACKEND,
      "/cards": BACKEND,
      "/whoami": BACKEND,
      "/mcp": BACKEND,
      "/.well-known": BACKEND,
    },
  },
});