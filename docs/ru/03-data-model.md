# 03. Модель данных

> **Не актуально.** Русский перевод устарел и отстаёт от английского оригинала; источник истины — [английская версия](../03-data-model.md).

(Оригинал: [../03-data-model.md](../03-data-model.md))

SQLite (WAL). Правила проектирования, которые обязаны пережить будущие
изменения, даже когда соответствующие фичи ещё не реализованы:

1. У каждой сущности верхнего уровня есть `project_id`. Не обсуждается.
2. Всё, что действует — **actor** (`human` или `agent`). Никакого
   разбиения на колонки `user_id` / `agent_id` в таблицах действий нет
   нигде.
3. ID — ULID (TEXT). Метки времени — ISO-8601 UTC в TEXT. JSON хранится в
   TEXT-колонках: в SQLite нет jsonb, в запросах используется
   `json_extract`.
4. `events` — append-only; это источник для SSE-ленты и аудита.
5. Поля мультипользовательности/авторизации (`auth_hash`, токены)
   существуют уже сейчас, но остаются NULL — интерактивный UI
   авторизации намеренно отложен.

```
workspace ─< project ─< card ─< attempt
                │          └─< card_links >─ card
                ├─< project_members >─ actor ── humans / agents
                ├─< skill (project or shared)
                └─< translation_jobs
        actor ─< api_token
        events ──(project_id, card_id?, attempt_id?, actor_id?)
```

## DDL

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE workspaces (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL
);

CREATE TABLE projects (
  id         TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL REFERENCES workspaces(id),
  name       TEXT NOT NULL,
  prefix     TEXT NOT NULL UNIQUE,           -- card key prefix, e.g. KBN
  card_seq   INTEGER NOT NULL DEFAULT 0,     -- per-project counter, bumped in-transaction
  settings   TEXT NOT NULL DEFAULT '{}',     -- see 09 for keys
  created_at TEXT NOT NULL
);

CREATE TABLE actors (
  id   TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('human','agent')),
  name TEXT NOT NULL UNIQUE
);

CREATE TABLE humans (
  actor_id     TEXT PRIMARY KEY REFERENCES actors(id) ON DELETE CASCADE,
  email        TEXT UNIQUE,
  auth_hash    TEXT,          -- reserved: login exists in schema, not in UI yet
  default_lang TEXT NOT NULL DEFAULT 'en'
);

CREATE TABLE agents (
  actor_id     TEXT PRIMARY KEY REFERENCES actors(id) ON DELETE CASCADE,
  level        INTEGER NOT NULL DEFAULT 1,   -- project_members.level overrides this
  model        TEXT,
  driver       TEXT NOT NULL DEFAULT 'claude-code',
                                             -- 'claude-code' | 'custom:<path>' (05-session-driver)
  config       TEXT NOT NULL DEFAULT '{}',   -- static runner/driver config snapshot
  status       TEXT NOT NULL DEFAULT 'idle'
               CHECK (status IN ('idle','working','paused','offline')),
  last_seen_at TEXT
);

CREATE TABLE project_members (
  project_id TEXT NOT NULL REFERENCES projects(id),
  actor_id   TEXT NOT NULL REFERENCES actors(id),
  role       TEXT NOT NULL DEFAULT 'member'
             CHECK (role IN ('owner','maintainer','member','viewer')),
  level      INTEGER,                        -- per-project override of agent.level
  domains    TEXT NOT NULL DEFAULT '[]',     -- restricted domains; [] = all
  PRIMARY KEY (project_id, actor_id)
);

CREATE TABLE cards (
  id         TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  number     INTEGER NOT NULL,               -- assigned together with projects.card_seq bump
  key        TEXT NOT NULL,                  -- 'KBN-42', stable, display + cross-ref
  stage      TEXT NOT NULL DEFAULT 'backlog'
             CHECK (stage IN ('backlog','refinement','ready','in_progress',
                              'review_queue','in_review','done')),
  priority   INTEGER NOT NULL DEFAULT 2,     -- 0=P0 critical .. 3=P3
  min_level  INTEGER NOT NULL DEFAULT 1,
  domain     TEXT NOT NULL DEFAULT 'code',   -- code|devops|docs|research|infra (open set)
  labels     TEXT NOT NULL DEFAULT '[]',     -- JSON array of strings
  flags      TEXT NOT NULL DEFAULT '{}',     -- JSON: {"needs_human":bool,"risk":"low|medium|high",
                                             --        "suggest_split":bool}
  title_en   TEXT NOT NULL,
  description_en TEXT NOT NULL DEFAULT '',
  i18n       TEXT NOT NULL DEFAULT '{}',     -- {lang:{title,description,src_hash,translated_at}}
  acceptance TEXT NOT NULL DEFAULT '[]',     -- [{id,text,verify}] — 04-card-spec
  verification TEXT NOT NULL DEFAULT '[]',   -- [{cmd, note}]
  context_pointers TEXT NOT NULL DEFAULT '[]', -- [{path,note}]
  docs_notes TEXT,                            -- refinement output: where/how to work
  branch     TEXT,                           -- primary branch (07-git)
  canonical_hash TEXT,                       -- sha256(title_en+description_en), i18n staleness
  assignee_actor_id TEXT REFERENCES actors(id), -- mirrors live lease, UI convenience only
  created_by TEXT NOT NULL REFERENCES actors(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (project_id, number),
  UNIQUE (key)
);

CREATE TABLE card_links (
  from_card TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  to_card   TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  type      TEXT NOT NULL CHECK (type IN ('blocked_by','parent','relates','split_from')),
  PRIMARY KEY (from_card, to_card, type)
);

CREATE TABLE attempts (
  id         TEXT PRIMARY KEY,
  card_id    TEXT NOT NULL REFERENCES cards(id),
  actor_id   TEXT NOT NULL REFERENCES actors(id),
  stage_from TEXT NOT NULL,                  -- stage at claim time (audit trail)
  status     TEXT NOT NULL DEFAULT 'leased'  -- leased → completed|failed|expired|abandoned
             CHECK (status IN ('leased','completed','failed','abandoned','expired')),
  outcome    TEXT CHECK (outcome IN ('success','partial','failure')),
  failure_class TEXT
             CHECK (failure_class IN ('spec_unclear','too_hard','test_fail','env',
                                      'access','timeout','other')),
  summary    TEXT,                           -- debrief, cap via limits.* (04, 09-config)
  suggestion TEXT,                           -- debrief "what should have been done" (04)
  verification_results TEXT NOT NULL DEFAULT '[]',
                                             -- [{cmd,ok,output_ref}] as REPORTED (06, 07-gate)
  pointers   TEXT NOT NULL DEFAULT '{}',     -- {branch,commits:[],transcript,files:[],stash:[]}
  usage      TEXT NOT NULL DEFAULT '{}',     -- {input_tokens,output_tokens,cost_usd,seconds}
  lease_expires_at TEXT NOT NULL,
  heartbeat_at     TEXT,
  started_at TEXT NOT NULL,
  ended_at   TEXT
);

CREATE TABLE card_branches (                  -- branch <-> card ledger, 07-git
                                              -- state is REPORTED (agent or wrapper), never probed
  card_id  TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  branch   TEXT NOT NULL,
  base     TEXT NOT NULL DEFAULT 'main',
  status   TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','pushed','merged','abandoned')),
  head_sha TEXT,                              -- as reported
  reported_at TEXT,
  PRIMARY KEY (card_id, branch)
);

CREATE TABLE translation_jobs (               -- queue claimed by the external
                                              -- translation service (09)
  id         TEXT PRIMARY KEY,
  card_id    TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  lang       TEXT NOT NULL,
  src_hash   TEXT NOT NULL,                  -- idempotency key (card, lang, src_hash)
  status     TEXT NOT NULL DEFAULT 'queued'
             CHECK (status IN ('queued','leased','done','failed')),
  lease_expires_at TEXT,
  attempts   INTEGER NOT NULL DEFAULT 0,     -- retried until translation.max_attempts (09)
  error      TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (card_id, lang, src_hash)
);

CREATE TABLE skills (
  id         TEXT PRIMARY KEY,
  project_id TEXT REFERENCES projects(id),   -- NULL = workspace-shared skill
  name       TEXT NOT NULL,
  version    INTEGER NOT NULL DEFAULT 1,
  content    TEXT NOT NULL,                  -- SKILL.md body
  sha        TEXT NOT NULL,                  -- content hash, workers sync by it
  UNIQUE (project_id, name)
);

CREATE TABLE events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  type       TEXT NOT NULL,                  -- card.moved, card.flagged, attempt.started,
                                             -- attempt.debriefed, review.done, comment.added, ...
  card_id    TEXT,
  attempt_id TEXT,
  actor_id   TEXT,
  payload    TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX idx_events_project ON events (project_id, id);  -- SSE cursor = events.id
CREATE INDEX idx_events_card    ON events (card_id, id);

CREATE TABLE api_tokens (
  id             TEXT PRIMARY KEY,
  actor_id       TEXT NOT NULL REFERENCES actors(id),
  token_hash     TEXT NOT NULL,              -- sha256 of the raw token; raw shown once
  project_scopes TEXT NOT NULL DEFAULT '[]', -- JSON array of scopes,
                                             -- each naming something: "project:<id>"
                                             -- for board tools, "jobs:<kind>"
                                             -- for job services (06)
  created_at     TEXT NOT NULL,
  expires_at     TEXT,
  revoked_at     TEXT
);

CREATE INDEX idx_cards_queue   ON cards (project_id, stage, priority, min_level);
CREATE INDEX idx_cards_assignee ON cards (assignee_actor_id);
CREATE INDEX idx_attempts_card  ON attempts (card_id, started_at);
CREATE INDEX idx_links_to       ON card_links (to_card, type);
```

## Заметки

- **Генерация ключей.** `INSERT INTO cards` выполняется в одной
  транзакции:
  `UPDATE projects SET card_seq = card_seq + 1 ...; SELECT card_seq;`
  затем `key = prefix || '-' || number`. Номера никогда не
  переиспользуются.
- **Внешняя очередь работы.** Строки `translation_jobs` ставит в очередь
  сервер, когда меняется `canonical_hash` и `translation.mode != off`
  (проработка или явное обновление); claim/lease/истечение используют ту
  же машинерию и те же TTL-семантики, что и попытки карточек; задача
  повторяется до `translation.max_attempts`. Потребитель — отдельный
  процесс: сервер никогда не переводит (09-external-work). Будущие типы
  задач (CI, эмбеддинги) добавляют свои таблицы очередей той же формы.
- **Аренда = живая попытка.** Карточка арендована тогда и только тогда,
  когда есть строка попытки со
  `status='leased' AND lease_expires_at > now`. `assignee_actor_id` —
  копия для дешёвой отрисовки в UI; авторитетна строка попытки.
  Housekeeping-задача переводит истёкшие аренды в `status='expired'`,
  снимает assignee и применяет маршрутизацию отказа `timeout`.
- **Ревью** хранятся событиями (`type='review.done'`, payload
  `{attempt_id, verdict, items:[{id, pass, note}]}`) плюс комментарии с
  замечаниями по пунктам. Отдельной таблицы reviews в v1 нет — вернуться,
  если агрегирующие запросы начнут болеть.
- **Комментарии** — тоже события (`type='comment.added'`, payload
  `{text}`): меньше таблиц, и лента уже имеет форму событий. Вернуться,
  если понадобится ветвление тредов.
- **`status` попытки против `outcome`.** `status` — про жизнь строки:
  `leased` → `completed` (агент сам закрыл), `failed` (закрыта с дебрифом
  отказа), `expired` (housekeeping: аренда умерла), `abandoned` (человек
  руками снял живую аренду — это аудируется и всё равно считается
  провалом). `outcome` — вердикт дебрифа: `success`, `failure` или
  `partial` — часть спецификации сделана (обычно за этим следует
  `split_card`, M2). `partial` считается в бюджете попыток так же, как
  провал: его ничем не вычесть, и ни один вердикт ревью не отменяет
  списание (то, что ревьюер принял сделанное и разрезал остальное, — это
  способ доделать работу, а не способ стереть счёт). `stage_from`
  пишется при захвате и читается только через `get_attempts`.
- **Каждая строка событий привязана к проекту.** `events.project_id` не
  null для любого зарегистрированного типа, включая семейства `actor.*`
  и `skill.*`: актёр может быть общим для нескольких проектов, но
  *действие*, которое он совершил, произошло внутри одного из них.
  Межпроектная лента — это объединение по scope, а не изменение схемы
  (10-M3).
- **Словарь scope'ов токена.** Строка scope называет что-то конкретное:
  `project:<project_id>` для инструментов доски, `jobs:<kind>` для
  сервисов задач из 06-jobs. Выдача токена для проекта подразумевает
  scope этого проекта; а указанный в списке scope, который не называет
  ничего (одиночное `project:`), приводит к ошибке при выпуске токена — и
  никогда не становится scope, который невозможно выполнить.
- Счёты бюджета попыток («проваленные попытки на уровень») выводятся
  запросом, не хранятся. Строка `attempts` считается, когда верна **любая
  из двух ветвей**: её `status` — один из `failed | expired | abandoned`
  (`attempts.models.COUNTED_STATUSES`) **или** её `outcome` — один из
  `failure | partial` (`COUNTED_OUTCOMES`). Ветвь по статусу нужна для
  строк, которые так и не получили outcome: аренду, закрытую
  housekeeping-проходом, описывают `status='expired'` и `outcome` NULL, а
  `outcome != 'success'` для NULL не верно — такой предикат молча
  вычёркивает самый частый отказ в конфигурации без ранера, поэтому этот
  запрос неверный, а верны наборы выше. Проваленное ревью списывает
  бюджет, не добавляя строки: события `review.done` несут `attempt_id`,
  тот же запрос считает и эти события, и каждое относится к уровню
  актёра, сделавшего эту попытку (02-reviews).
- **Уровень приписывается по текущему уровню актёра**: он читается из
  `project_members.level` с откатом на `agents.level`. Попытка не хранит
  снимок уровня, поэтому агент, которому переназначили уровень, волочит
  за собой свои старые провалы. На M1 с этим смирились (переназначение
  уровня — редкость, а старый провал, перенесённый на новый уровень, лишь
  заставляет эскалацию сработать там раньше — а лестница должна указывать
  именно туда). Если историю
  нужно перестать двигать, честное исправление — колонка `level` в
  `attempts`: это изменение схемы, то есть этот DDL плюс новая ревизия, а
  не более хитрый запрос.
- **Прагмы принадлежат соединению.** `PRAGMA foreign_keys = ON` выше
  выполняется на том соединении, которое строило схему, и больше ни на что
  не влияет: SQLite открывает каждое *новое* соединение с выключенными
  внешними ключами. Поэтому прагму применяют там, где открывают соединения
  (`core.db`, и write-транзакцию, и read-соединение), — иначе FK-оговорки
  из этого DDL остаются декорацией, которую база никогда не соблюдает.
  `journal_mode = WAL` — исключение: он записан в самом файле, поэтому
  его не нужно повторять на каждом соединении.
- **Ссылка — это строка, поэтому её можно удалить.** В `card_links` нет
  колонки статуса: отношение `blocked_by` либо существует, либо нет, и
  удалить его — это delete через сервис карточек (`unlink_card`,
  06-tools), который пишет событие `card.unlinked`. Правила «один
  проект» и «без циклов» — в 02-rules; без пути удаления класс отказов
  `env` может навсегда приковать карточку.
