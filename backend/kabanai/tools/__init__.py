"""Repository-side readers — the half of the machinery that looks at the checkout.

Nothing in here is a board module: no tables, no repo, no service layer, no
events, and nothing that opens the database. The board holds no repositories and
runs no git (07-git-integration), so a fact about a repository can only be
learned on this side of the wire and reported outward. What a reader here prints
becomes a board act through **the user's own wiring** — a commit hook, a CI job,
or a human pasting a command (docs/09-external-work-services names that wiring as
the user's job, not a board feature).

That is also why these readers never run the commands they print: printing an
invocation is the whole of the contract, and executing it would put a repository
process in the position of writing board rows behind the operator's back.
"""
