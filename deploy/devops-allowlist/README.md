# devops-allowlist — the host-side template for devops execution (KBN-95)

The host-side half of the devops execution contract shaped by KBN-95: the
permission-allowlist template (`settings.json`, next to this file) and these
setup notes. An artifact, not server code — the board server never reads,
installs or executes anything here (docs/09 hard rules; docs/07: "kabanai
builds no session dispatch of its own"). The allowlist is consumed by the
agent CLI on the host, never by the board; the server holds no host
credentials and touches no host.

## What opening devops execution means

docs/09's Security stance shaped the mechanism: a dedicated unprivileged
user on the target box, `sudo` granted only for the specific commands the
allowlist names — never a blanket root grant — and the board's existing
gates as the safety net:

- a success report must name every declared `verification` command before
  the attempt closes (`INCOMPLETE_VERIFICATION`,
  `backend/kabanai/modules/attempts/service.py`);
- `review_queue` entry refuses unless every declared command passed as
  reported (`backend/kabanai/modules/cards/service.py`);
- the reviewer re-runs every declared command (docs/07, verification gate);
- `risk=high` refuses an agent reviewer with `ROLE_REQUIRED` carrying
  `details.risk` — the human gate
  (`backend/kabanai/modules/reviews/service.py`).

`tests/test_devops_card.py` walks those board-side gates on a repoless
devops card and greps this template: every allow entry names a specific
command, and no blanket-root line ships in it.

## Host setup — the dedicated unprivileged user

1. Create the user the devops agent sessions run as on the target box
   (example: `kaban-ops`). No password login, no blanket sudo grant — the
   stance docs/09 names is targeted `sudo` only.
2. Grant `sudo` for exactly the commands the allowlist names. A sudoers
   fragment mirroring `settings.json` (adjust the binary paths to the box):

       kaban-ops ALL=(root) NOPASSWD: /usr/bin/nginx -t
       kaban-ops ALL=(root) NOPASSWD: /usr/bin/nginx -s reload
       kaban-ops ALL=(root) NOPASSWD: /usr/bin/systemctl status kaban-ops.service
       kaban-ops ALL=(root) NOPASSWD: /usr/bin/systemctl restart kaban-ops.service
       kaban-ops ALL=(root) NOPASSWD: /usr/bin/systemctl daemon-reload
       kaban-ops ALL=(root) NOPASSWD: /usr/bin/journalctl -u kaban-ops.service *

   The fragment mirrors the allowlist's `sudo` entries; the unprivileged
   entries (`curl`, `systemctl is-active`) need no sudoers line. Install
   it with `visudo -f /etc/sudoers.d/kaban-ops` (mode 0440). The rule the
   fragment follows: the sudoers list and the allowlist name the same
   commands, and neither carries a wildcard that covers more than one
   command. A sudoers command that is the `ALL` keyword is the blanket
   grant this contract forbids — the test suite's grep leg refuses it
   shipping in either file.
3. Run the agent CLI session as that user — or let the agent CLI ssh to
   the box from wherever it runs (docs/07: where the work happens is the
   operator's choice, not a board feature).
4. Install the allowlist: merge the `permissions.allow` entries of
   `settings.json` into the settings file the agent CLI reads for those
   sessions on the host. The entries use the CLI's own permission
   vocabulary (`Bash(...)` rules); the template is strict JSON because the
   settings file is, and the prose lives here.

## Editing the template

Every allow entry names a specific command: `Bash(<binary> <specific
argument>)`, optionally with the CLI's trailing `:*` prefix marker. A
`sudo` entry names what it does beyond the binary. Never add: a bare
`sudo`, a `sudo` whose arguments are a wildcard, a root-shell escape —
`su`, `-i`, `-s`, `bash` or `sh` in the head position, with or without
the `sudo` prefix — or an entry that is a bare wildcard.
`tests/test_devops_card.py` refuses any of these shipping — the
acceptance's "never blanket root" made executable.

## The container decision

docs/10 open question #2, decided and recorded there by KBN-95:
verification commands run on the host exactly as the card declares them —
no container by default. The blast radius is bounded by this allowlist and
the unprivileged user above; container-by-default is recorded as a
candidate, not built. The board couples the verification record to no
executor.
