# 06. Справочник MCP-инструментов

(Оригинал: [../06-mcp-api.md](../06-mcp-api.md))

Транспорт: сервер доски держит MCP HTTP-эндпоинт (`POST /mcp`, streamable
HTTP). Авторизация: `Authorization: Bearer <api token>`, токен отображается
на actor с областями проектов (`api_tokens.project_scopes`). Уровни и роли
проверяются на сервере при каждом вызове — утверждению агента о том, что он
L2, веры нет.

Каждый изменяющий инструмент пишет строку в `events` и обновляет
`cards.updated_at`.

## Инструменты

| Инструмент | Мин. уровень | Аргументы → эффект |
|---|---|---|
| `whoami` | — | → id actor, уровень, области проектов, текущая живая аренда, если есть |
| `next_task` | 1 | `{project?, domains?}` → захватывает и возвращает верхнюю доступную карточку (атомарный захват + создание аренды, 05-pickup). Иначе `NO_TASK` |
| `claim_task` | 1 | `{card_key}` → аренда, либо `ALREADY_CLAIMED {assignee, expires_at}` |
| `heartbeat` | — | `{attempt_id?}` → продлить аренду (неявно это делает любой аутентифицированный вызов; явный вызов нужен для долгих тихих периодов) |
| `get_card` | 1 | `{card_key, include_debriefs?: 0..N}` → текстовый payload для агента (04-payload). По умолчанию N = `limits.debriefs_in_payload`; `0` убирает секцию, значение больше N сжимается до N (payload всё равно ограничен `limits.card_payload_tokens`) |
| `get_card_raw` | 1 | `{card_key}` → полная JSON-карточка, включая ссылки и флаги |
| `list_cards` | 1 | `{project, stage?, domain?, unblocked_only=true, limit}` → компактные строки (key, title, priority, stage, min_level). Описания не возвращает никогда |
| `get_attempts` | 1 | `{card_key, limit?}` → история дебрифов (для археологии) |
| `update_card` | поля рефайнера: 2 | `{card_key, fields}` — L1 может обновлять только `context_pointers`, `labels`. L2 может обновлять поля спецификации (`title_en`, `description_en`, `acceptance`, `verification`, `docs_notes`, `priority`, `min_level` (только вверх — понижение только человеком), `branch`) |
| `move_stage` | зависит от стадии (таблица 02) | `{card_key, to, reason}` — проверяется по машине состояний; недопустимый переход → ошибка с перечнем допустимых |
| `complete_attempt` | 1 | `{attempt_id, outcome, verification_results?: [{cmd, ok, output_ref}], pointers?}` → закрывает попытку со `status=completed`; `outcome=success` при наличии проверочных команд требует всех ok-результатов для входа в `review_queue` |
| `post_debrief` | 1 | `{attempt_id, failure_class, summary (в пределах `limits.debrief_summary_tokens`), pointers, suggestion?}` → закрывает попытку как провал, применяет маршрутизацию (таблица 02) |
| `add_comment` | 1 | `{card_key, text}` → событие `comment.added` |
| `flag_card` | 1 ставить, `needs_human` снимать — только человеку | `{card_key, set?: {needs_human, risk, suggest_split, blocked_by: card_key}, clear?: [...]}` |
| `create_subtask` | 2 | `{parent_key, title_en, description_en, acceptance?, priority, domain} → новый ключ карточки` (стадия наследуется осмысленно: из `refinement`-родителя → `ready`) |
| `split_card` | 2 | `{card_key, children: [...], keep: "none\|summary"}` → атомарно создаёт дочерние и помечает родителя (`done` со ссылками `split_from`, или остаётся карточкой-сводкой). Главный инструмент проработки |
| `link_branch` | 1 | `{card_key, branch, base}` → регистрация в `card_branches` (стековая ветка, если base — другая карточная ветка, 07) |
| `record_review` | 2 (человек: maintainer+) | `{card_key, attempt_id, items: [{id, pass, note?}], verdict}` → двигает карточку по правилам 02-review |
| `request_merge` | 2 | `{card_key}` → проверяет пройденное ревью + порядок мерджа, возвращает контракт мерджа `{base, branch}`; сам мердж/push исполняется и репортится — в MVP без ранера самим агентом, позже обвязкой (07-merge) |
| `report_branch_state` | 1 | `{card_key, branch, state: pushed\|merged\|abandoned, head_sha?}` → обновляет журнал `card_branches`; в MVP без ранера его отправляет сам агент, позже это станет обязанностью обвязки |

## Конвенции

- **Ошибки** структурированы: `{error: {code, message, legal?}}` с кодами
  `NO_TASK, ALREADY_CLAIMED, ILLEGAL_MOVE, LEVEL_REQUIRED, NOT_LEASE_HOLDER,
  STALE_LEASE, UNKNOWN_CARD, BUDGET`. `STALE_LEASE` означает, что аренду
  теперь держит другой — агент обязан остановиться и перечитать карточку.
- **Идемпотентность**: `claim_task` и `complete_attempt` идемпотентны по
  `(attempt_id)` — после сетевого сбоя можно повторять.
- **Никакого сырого SQL, никакого прямого доступа к таблицам** через MCP.
  Всё идёт через инструменты, чтобы инварианты (аренды, машина состояний,
  уровни) держались.
- **Агенты используют обычный терминальный git, никаких MCP-инструментов git
  нет** (их не существует). MCP выдаёт *грант на мердж* (`request_merge`) и
  принимает *сообщённое состояние* (`report_branch_state`). Кто физически
  push'ит и мерджит: в MVP без ранера сам агент (модель доверия, 07-mvp),
  после появления обвязки — она (исполнение, 07-layout).
- Инструмента `search_code` нет: агент грепает свой worktree. Серверное
  зеркало с поиском — опциональная будущая надстройка (10-candidates).

## REST-контракт «сервисов задач» (не MCP)

Не-агентские исполнители (сегодня сервис переводов; позже CI/эмбеддинги)
используют небольшой REST-набор с токенами области `jobs:*`:

```
POST /jobs/translations/claim        → {job:{id, card_id, lang, src_hash,
                                            source:{title, description}}} | NO_JOB
POST /jobs/translations/{id}/result  → {title, description}   # кладётся в cards.i18n
POST /jobs/translations/{id}/fail    → {error}                # повторяется до лимита попыток
```

Захват использует ту же атомарную машинерию claim/lease/TTL, что и
`claim_task` (05-leases); задачи идемпотентны по `(card_id, lang, src_hash)`.
- REST API доски (веб-UI) делит один сервисный слой с MCP-инструментами;
  MCP — тонкий транспорт, а не вторая реализация.
