# 03. Модель данных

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
5. Поля мультипользовательскости/авторизации (`auth_hash`, токены)
   существуют уже сейчас, но остаются NULL — интерактивный UI
   авторизации намеренно отложен.

```
workspace ─< project ─< card ─< attempt
                │          └─< card_links >─ card
                ├─< project_members >─ actor ── humans / agents
                ├─< skill (проектный или общий)
                └─< translation_jobs
        actor ─< api_token
        events ──(project_id, card_id?, attempt_id?, actor_id?)
```

## DDL

Код ниже — англоязычный как есть (идентификаторы и enum-значения — часть
контракта):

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
  prefix     TEXT NOT NULL UNIQUE,           -- префикс ключа карточки, напр. KBN
  card_seq   INTEGER NOT NULL DEFAULT 0,     -- счётчик проекта, инкремент в транзакции
  settings   TEXT NOT NULL DEFAULT '{}',     -- ключи см. в 09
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
  auth_hash    TEXT,          -- задел: логин есть в схеме, но пока не в UI
  default_lang TEXT NOT NULL DEFAULT 'en'
);

CREATE TABLE agents (
  actor_id     TEXT PRIMARY KEY REFERENCES actors(id) ON DELETE CASCADE,
  level        INTEGER NOT NULL DEFAULT 1,   -- project_members.level перекрывает это
  model        TEXT,
  driver       TEXT NOT NULL DEFAULT 'claude-code',
                                             -- 'claude-code' | 'custom:<path>' (05-session-driver)
  config       TEXT NOT NULL DEFAULT '{}',   -- снимок статики конфига ранера/драйвера
  status       TEXT NOT NULL DEFAULT 'idle'
               CHECK (status IN ('idle','working','paused','offline')),
  last_seen_at TEXT
);

CREATE TABLE project_members (
  project_id TEXT NOT NULL REFERENCES projects(id),
  actor_id   TEXT NOT NULL REFERENCES actors(id),
  role       TEXT NOT NULL DEFAULT 'member'
             CHECK (role IN ('owner','maintainer','member','viewer')),
  level      INTEGER,                        -- проектная перезапись agent.level
  domains    TEXT NOT NULL DEFAULT '[]',     -- ограниченные домены; [] = все
  PRIMARY KEY (project_id, actor_id)
);

CREATE TABLE cards (
  id         TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  number     INTEGER NOT NULL,               -- присваивается вместе с инкрементом projects.card_seq
  key        TEXT NOT NULL,                  -- 'KBN-42', стабильный, для отображения и сносок
  stage      TEXT NOT NULL DEFAULT 'backlog'
             CHECK (stage IN ('backlog','refinement','ready','in_progress',
                              'review_queue','in_review','done')),
  priority   INTEGER NOT NULL DEFAULT 2,     -- 0=P0 критично .. 3=P3
  min_level  INTEGER NOT NULL DEFAULT 1,
  domain     TEXT NOT NULL DEFAULT 'code',   -- code|devops|docs|research|infra (открытый набор)
  labels     TEXT NOT NULL DEFAULT '[]',     -- JSON-массив строк
  flags      TEXT NOT NULL DEFAULT '{}',     -- JSON: {"needs_human":bool,"risk":"low|medium|high",
                                             --        "suggest_split":bool}
  title_en   TEXT NOT NULL,
  description_en TEXT NOT NULL DEFAULT '',
  i18n       TEXT NOT NULL DEFAULT '{}',     -- {lang:{title,description,src_hash,translated_at}}
  acceptance TEXT NOT NULL DEFAULT '[]',     -- [{id,text,verify}] — 04-card-spec
  verification TEXT NOT NULL DEFAULT '[]',   -- [{cmd, note}]
  context_pointers TEXT NOT NULL DEFAULT '[]', -- [{path,note}]
  docs_notes TEXT,                            -- вывод проработки: где и как работать
  branch     TEXT,                           -- основная ветка (07-git)
  canonical_hash TEXT,                       -- sha256(title_en+description_en), устаревание i18n
  assignee_actor_id TEXT REFERENCES actors(id), -- копия живой аренды, только для UI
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
  stage_from TEXT NOT NULL,                  -- стадия на момент захвата (журнал)
  status     TEXT NOT NULL DEFAULT 'leased'  -- leased → completed|failed|expired|abandoned
             CHECK (status IN ('leased','completed','failed','abandoned','expired')),
  outcome    TEXT CHECK (outcome IN ('success','partial','failure')),
  failure_class TEXT
             CHECK (failure_class IN ('spec_unclear','too_hard','test_fail','env',
                                      'access','timeout','other')),
  summary    TEXT,                           -- дебриф, потолок через limits.* (04, 09-config)
  suggestion TEXT,                           -- дебриф «что надо было сделать» (04)
  verification_results TEXT NOT NULL DEFAULT '[]',
                                             -- [{cmd,ok,output_ref}] как СООБЩЕНО (06, 07-gate)
  pointers   TEXT NOT NULL DEFAULT '{}',     -- {branch,commits:[],transcript,files:[],stash:[]}
  usage      TEXT NOT NULL DEFAULT '{}',     -- {input_tokens,output_tokens,cost_usd,seconds}
  lease_expires_at TEXT NOT NULL,
  heartbeat_at     TEXT,
  started_at TEXT NOT NULL,
  ended_at   TEXT
);

CREATE TABLE card_branches (                  -- журнал ветка <-> карточка, 07-git
                                              -- состояние СООБЩАЕТСЯ (агентом или обвязкой), никогда не зондируется
  card_id  TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  branch   TEXT NOT NULL,
  base     TEXT NOT NULL DEFAULT 'main',
  status   TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','pushed','merged','abandoned')),
  head_sha TEXT,                              -- как сообщено
  reported_at TEXT,
  PRIMARY KEY (card_id, branch)
);

CREATE TABLE translation_jobs (               -- очередь, которую забирает внешний
                                              -- сервис переводов (09)
  id         TEXT PRIMARY KEY,
  card_id    TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  lang       TEXT NOT NULL,
  src_hash   TEXT NOT NULL,                  -- ключ идемпотентности (card, lang, src_hash)
  status     TEXT NOT NULL DEFAULT 'queued'
             CHECK (status IN ('queued','leased','done','failed')),
  lease_expires_at TEXT,
  attempts   INTEGER NOT NULL DEFAULT 0,     -- повторять до translation.max_attempts (09)
  error      TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (card_id, lang, src_hash)
);

CREATE TABLE skills (
  id         TEXT PRIMARY KEY,
  project_id TEXT REFERENCES projects(id),   -- NULL = общий скил workspace
  name       TEXT NOT NULL,
  version    INTEGER NOT NULL DEFAULT 1,
  content    TEXT NOT NULL,                  -- тело SKILL.md
  sha        TEXT NOT NULL,                  -- хэш контента, по нему синхронизируют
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
CREATE INDEX idx_events_project ON events (project_id, id);  -- SSE-курсор = events.id
CREATE INDEX idx_events_card    ON events (card_id, id);

CREATE TABLE api_tokens (
  id             TEXT PRIMARY KEY,
  actor_id       TEXT NOT NULL REFERENCES actors(id),
  token_hash     TEXT NOT NULL,              -- sha256 от сырого токена; сырой показывается один раз
  project_scopes TEXT NOT NULL DEFAULT '[]', -- JSON-массив id проектов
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
  транзакции: `UPDATE projects SET card_seq = card_seq + 1 ...;
  SELECT card_seq;`, затем `key = prefix || '-' || number`. Номера никогда
  не переиспользуются.
- **Внешняя очередь работы.** Строки `translation_jobs` ставит сервер,
  когда меняется `canonical_hash` и `translation.mode != off` (проработка
  или явное обновление); claim/lease/истечение используют ту же машинерию и
  те же TTL, что и попытки карточек; задача повторяется до
  `translation.max_attempts`. Потребитель — отдельный процесс:
  сервер никогда не переводит (09-external-work). Будущие типы задач (CI,
  эмбеддинги)
  добавляют свои таблицы очередей той же формы.
- **Аренда = живая попытка.** Карточка занята тогда и только тогда, когда
  есть строка попытки со `status='leased' AND lease_expires_at > now`.
  `assignee_actor_id` — копия для дешёвой отрисовки в UI; авторитетна
  строка попытки. Housekeeping переводит истёкшие аренды в
  `status='expired'`, снимает исполнителя и применяет маршрутизацию
  `timeout`.
- **Ревью** хранятся событиями (`type='review.done'`, payload
  `{attempt_id, verdict, items:[{id, pass, note}]}`) плюс комментарии с
  замечаниями по
  пунктам. Отдельной таблицы reviews в v1 нет — вернуться, если начнут
  болеть агрегирующие запросы.
- **Комментарии** — тоже события (`type='comment.added'`, payload
  `{text}`): меньше таблиц, лента уже имеет форму событий. Вернуться, если
  понадобится ветвление тредов.
- **`status` попытки против `outcome`.** `status` — про жизнь строки:
  `leased` → `completed` (агент сам закрыл), `failed` (закрыта с дебрифом
  отказа), `expired` (housekeeping: аренда умерла), `abandoned` (человек
  руками снял живую аренду — аудируется и тоже считается провалом).
  `outcome` — вердикт дебрифа: `success`, `failure` или `partial`: часть
  спецификации сделана (обычно дальше `split_card`, M2); partial считается
  в бюджете попыток, если ревьюер позже не принял сделанное. `stage_from`
  пишется при захвате и читается только через `get_attempts`.
- Счёты бюджета попыток (проваленные попытки на уровень) выводятся
  запросом, не хранятся: запрос считает строки `attempts` с
  `outcome != 'success'` **плюс** события `review.done` с
  `verdict:'fail'` — они несут `attempt_id` и засчитываются на уровень
  автора этой попытки (02-reviews).
