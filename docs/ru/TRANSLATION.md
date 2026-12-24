# Russian mirrors: what each one was translated from

This file is a **ledger, not prose**. It records, for every English original in
this repository, the exact bytes the Russian mirror under `docs/ru/` was
translated from. A row whose hash no longer matches the file on disk means one
thing: **a translation card is owed**. It never means "the coder who moved the
English text should translate it" — a developer agent is not allowed to read or
write this directory (CLAUDE.md, task.md).

Who writes this file: a `docs-ru-sync` card, or the drift machinery that opens
one. Never a coding card, and never to make a failing check quiet.

Each row's Russian counterpart is the **same path under `docs/ru/`** — there is
no column for it because there is no choice to make.

| English original | SHA-256 at translation time | Translated on |
| --- | --- | --- |
| `README.md` | `c3e7024ee979fa7f2996b292a40072b5f9af25909e018416bb05b0860e5b1e6c` | 2026-12-24 |
| `docs/01-overview.md` | `0b8dc243f68b76e45489b89d808cb3029b8bc8e887be58a01a4ece0b51592d0c` | 2026-10-29 |
| `docs/02-lifecycle.md` | `befbce9a80caa788b3e572bac37834dcc5a0e897f9aca1fda9ecc132fadffe03` | 2026-10-29 |
| `docs/03-data-model.md` | `36603fdfe5567f7f11b0d98bae54a0bd416fcea612c13039bc6a2eea36415be0` | 2026-10-29 |
| `docs/04-card-spec.md` | `fee484cfce9ddb34b8ddc1bb97b1748f52e19561e4becf6e8434ca59b572c537` | 2026-10-29 |
| `docs/05-agents.md` | `9bfcdbe5cf532471811fd721134a322c56e109fe04d36edb388fd5be1823646b` | 2026-10-29 |
| `docs/06-mcp-api.md` | `2dfb606ad40cd858b048f80d07cfadd72541dd645e0bad3121e16e1b90ad0b6a` | 2026-10-29 |
| `docs/07-git-integration.md` | `24235661ad8f80d17213e8d65cf6f5a224c385029ea91e18a9d13bc332a792b9` | 2026-10-29 |
| `docs/08-web-ui.md` | `bf9bb38da5ce0b10e8cec12a9bf28682adbef4cac84769d78c232673cf4053f8` | 2026-10-29 |
| `docs/09-architecture.md` | `bf20060dab996014ce51eaf8aadfc96c49b07d95996e46705d5e4b85ca0b36fd` | 2026-10-29 |
| `docs/10-roadmap.md` | `0c4be1a7f18a57bf1a5133a47d26da5be86096c9a482b25c709b319ffd5f23f9` | 2026-10-29 |

## Not mirrored, on purpose

| English original | Why there is no Russian row |
| --- | --- |
| `docs/m0-cli-drive-through.md` | A record of what was observed on M0, not a spec; the rule that records are not specs (README, "Records, not specs") keeps it out of the mirrored set. |
| `docs/mcp-sdk-2.3.0-recipe.md` | The same: a dated recipe pinned to library versions, written for whoever re-pins them next. |
| `AGENTS.md` | Working instructions for whoever edits this repository, and the reader is expected to be the coding agent itself. A Russian copy would be a second authority sitting next to the first, in a directory its reader is told not to open. |
| `CLAUDE.md` | A symlink to `AGENTS.md` — the file Claude Code reads; carries no text of its own. |
| `task.md` | The same reasoning: the brief is handed to the agent that works in English, and a mirror of it would only ever be read by someone who does not need it. |

A new English doc under `docs/` needs a row here. Adding the row is the
translation card's job, not the card that wrote the English text.

## How drift is read

```console
$ sha256sum README.md docs/0*.md docs/1[0-9]*.md
```

…compared against the table above: a file whose current hash differs from its
row is **drifted**, and the fix is a card labeled `docs-ru-sync`, never an edit
from the coding branch that moved the English. This comparison is done by hand
until the drift checker exists (KBN-12); the checker reads the English files and
this table only, so it can run without anyone reading Russian, and it opens the
sync card itself rather than failing a coding card's test suite.

The board cannot notice any of this by itself: it holds no repositories and runs
no git (07-git-integration), so the signal lives in the repository. A user who
keeps documentation in several languages in their own project wires the card
creation they want — a commit hook calling `kabanai card add` is enough — and
that wiring is theirs, not a board feature (09-architecture).

---

# Русские зеркала: с чего переведено каждое

Это **журнал, а не текст**. Он хранит для каждого английского оригинала ровно те
байты, с которых было переведено русское зеркало в `docs/ru/`. Если хеш строки
больше не совпадает с файлом на диске, это значит одно: **нужна карточка на
перевод**. Это никогда не значит, что переводить должен тот, кто правил
английский, — разработчику-агенту нельзя ни читать этот каталог, ни писать в
него (CLAUDE.md, task.md).

Кто пишет этот файл: карточка с меткой `docs-ru-sync` или машинерия, которая
такую карточку открывает. Карточка-разработчик — нет, и никогда — чтобы
заставить проверялку молчать.

Русское зеркало каждой строки лежит под **тем же именем в `docs/ru/`**: колонки
для этого нет, потому что выбора нет.

В зеркале намеренно нет четырёх файла: `docs/m0-cli-drive-through.md` и
`docs/mcp-sdk-2.3.0-recipe.md` — это записи наблюдений, а не спецификация
(README, «Records, not specs»); `CLAUDE.md` и `task.md` — инструкции для того, кто
правит этот репозиторий, то есть для агента, который работает по-английски:
русская копия рядом с первоисточником была бы вторым авторитетом в каталоге,
которому его читателю велено не верить.

Новый английский документ в `docs/` требует строки здесь. Строку добавляет
карточка перевода, а не та, что написала английский текст.
