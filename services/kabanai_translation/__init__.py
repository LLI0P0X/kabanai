"""The translation service — the board's external job-claiming service (docs/09).

The consumer of the served translation queue (docs/06-jobs): the loop
`claim -> translate (ollama/API per project settings) -> post result`, against
the board's REST routes only — the service never opens the board DB (the
wrapper precedent, docs/09's "MCP + HTTPS only", read across), and the server
never translates (docs/09 hard rule): this package lives outside `backend/`,
shaped exactly like the agent runners (docs/09).

Stateless, N replicas (docs/09): the queue and the job leases serialize the
replicas; the service holds no shared state between runs.
"""
