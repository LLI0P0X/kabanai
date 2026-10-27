# 04. Спецификация карточки

(Оригинал: [../04-card-spec.md](../04-card-spec.md))

Карточка — это **спецификация, а не рассказ**. Основной потребитель — AI-агент
со свежей сессией и нулевым предыдущим контекстом. Всё, что есть в
карточке, должно отрабатывать свои токены.

## Заповеди

1. **Канонические поля — на английском**: `title_en`, `description_en`,
   `acceptance[].text`, `docs_notes`, `summary` дебрифа. Агенты читают
   только английский. Люди видят локализованные копии, созданные на
   проработке.
2. **Указатели вместо простыней.** Файлы — по путям, коммиты — по SHA,
   транскрипты — по URI. Никаких встроенных диффов, логов и выдержек из
   транскриптов в карточке.
3. **Тест самодостаточности** для `ready`: новая сессия, прочитавшая только
   payload карточки (ниже), обязана начать работать без вопросов. Если нет
   — карточке место в `refinement`.
4. **Жёсткие, но конфигурируемые бюджеты** (ключи в 09-config,
   перезаписываются по проектам): payload карточки ≤
   `limits.card_payload_tokens` (по умолчанию 1200), описание ≤
   `limits.description_words` (по умолчанию 400), встраиваемая история =
   последние `limits.debriefs_in_payload` дебрифов (по умолчанию 3).
   Превышение — **отказ с ошибкой `BUDGET`**, никогда «тихое» усечение:
   создатель обязан сжать.

## Справочник полей

| Поле | Тип | Примечание |
|---|---|---|
| `key` | текст | `KBN-42`. Стабильная ссылка и для человека, и для агента, попадает в сообщения коммитов |
| `title_en` | текст | потолок `limits.title_chars` (80), повелительное наклонение: "Add retry with backoff to upload client" |
| `description_en` | текст | Что и зачем. Потолок `limits.description_words` (400). Никаких эссе про реализацию — для этого `docs_notes` |
| `acceptance` | JSON | `[{id, text, verify}]` — см. ниже |
| `verification` | JSON | `[{cmd, note}]` — shell-команды, которые обязаны пройти; якорь ревью |
| `context_pointers` | JSON | `[{path, note}]` — файлы/модули, где живёт работа. Главный рычаг экономии контекста: агент открывает их, а не исследует репозиторий |
| `docs_notes` | текст | Вывод проработки: "работай в `src/uploader/`, следуй образцу из X, Y не трогай". Инструкция для агента |
| `priority` | int 0–3 | 0=P0. При равных — `created_at` asc |
| `min_level` | int | Право на захват. Поднимается эскалацией (02) |
| `domain` | текст | Маршрутизация: `code`, `devops`, `docs`, `research`, `infra`. Пулы исполнителей фильтруют по нему |
| `labels` | JSON-массив | Свободные. Особые метки: `risky` (нужно человеческое ревью), `spike` (исследование, ветка не нужна) |
| `flags` | JSON | `needs_human` (bool), `risk` (`low\|medium\|high`, по умолчанию из настроек проекта) |
| `branch` | текст | Основная ветка, назначается на проработке (07-git) |
| `links` | производное | `blocked_by` / `parent` / `split_from` / `relates`. Блокеры обязаны быть в `done`, чтобы карточку можно было взять |

## Критерии приёмки

Каждый пункт проверяется независимо:

```json
[
  {"id": "a1", "text": "Upload retries 3 times with exponential backoff on 5xx", "verify": "test"},
  {"id": "a2", "text": "Retry counter exposed as upload_retries_total metric",   "verify": "manual"}
]
```

`verify`: `test` (покрыто названным тестом или командой), `command`
(проверяется одной из команд `verification`), `manual` (суждение ревьюера).
Ревью выставляет вердикт по каждому id (02-reviews).

## i18n

- Колонка `i18n`: `{"ru": {"title": "...", "description": "...",
  "src_hash": "<sha256 канона на момент перевода>",
  "translated_at": "..."}}`.
- Устаревание считается сравнением `src_hash` с живым `canonical_hash`; UI
  показывает предупреждающий бейдж. Задачи на перевод ставятся **только на
  проработке или по явному обновлению**, никогда автоматически на каждое
  изменение канона — чтобы расхождение оставалось видимым.
- **Сервер никогда не вызывает модель для перевода.** Изменение канона
  ставит строки в `translation_jobs`; внешний сервис переводов забирает и
  выполняет их (09-external-work, 06-jobs). Конфиг провайдера (`api` \|
  `local` ollama) живёт в настройках проекта и относится к сервису, а не к
  серверу. Машинный перевод помечается в UI.
- Агенты никогда не читают локализованные поля. Пункты `acceptance` в v1 не
  переводятся (вердикты ревью ссылаются на id, поэтому люди могут читать
  английские id с параллельным показом позже).

## Дебриф попытки

Каждая попытка заканчивается ровно одним объектом дебрифа. В MVP без ранера
его пишет сам агент — отсечкой служат истечение аренды и авто-дебриф
`timeout` (05-mvp). Когда появится обвязка, она будет заполнять пропуски,
оставленные агентом (05-runner). Схема, которая ложится в колонки
`attempts`:

```json
{
  "outcome": "failure",
  "failure_class": "too_hard",
  "summary": "Implemented backoff in uploader/client.py but the streaming path in uploader/stream.py fights the retry wrapper; needs a Uploader protocol change first.",
  "pointers": {
    "branch": "kaban/KBN-42-upload-retry",
    "commits": ["9f2c1ab"],
    "transcript": "runs/2026-10-27/KBN-42-a4f3.jsonl",
    "files": ["src/uploader/retry.py"]
  },
  "usage": {"input_tokens": 41200, "output_tokens": 7800, "cost_usd": 0.62, "seconds": 640},
  "suggestion": "Split: subtask 'introduce Uploader protocol' is independent and L1-sized."
}
```

Правила:

- Потолок `summary`: `limits.debrief_summary_tokens` (по умолчанию 500),
  контролируется сервером на каждой записи; обвязка (когда появится) также
  проверяет до подсказки. Длинный текст отвергается, а не усекается молча
  — агент обязан сжать.
- Перечисление `failure_class` задаёт маршрутизацию (таблица 02-lifecycle).
  `outcome` — это `success` | `partial` | `failure`: `partial` означает, что
  часть спецификации сделана (за этим должна пойти разбивка на соседние
  карточки — `split_card`, M2), и он считается в бюджете попыток, если
  ревьюер позже не принял сделанное (03).
- `verification_results` — **не** часть объекта дебрифа: их пишет
  `complete_attempt` в строку попытки (03); ревьюер перезапускает те же
  команды (07-gate).
- Последние `limits.debriefs_in_payload` (по умолчанию 3) дебрифа
  встраиваются в payload агента, **сначала самые свежие**, под заголовком
  "Previous attempts". Доступ к более старым и к полным транскриптам —
  явный MCP-вызов (`get_attempts`), который агент делает, только когда
  сам решает, что нужна археология.
- Дебрифы успеха тоже пишутся: в них зафиксировано, что где оказалось, —
  это позволяет обновлять `docs_notes` на следующей проработке.

## Payload для агента (ответ `get_card`)

```text
CARD KBN-42 [ready] domain=code priority=P1 min_level=1
TITLE: Add retry with backoff to upload client
DESCRIPTION: ...
DOCS: work in src/uploader/, follow pattern in src/downloader/retry.py
CONTEXT: src/uploader/client.py (upload entry), src/uploader/stream.py (streaming path)
ACCEPTANCE: a1: ... (verify=test) | a2: ... (verify=manual)
VERIFICATION: $ uv run pytest tests/uploader -q && $ ruff check src/uploader
BRANCH: kaban/KBN-42-upload-retry (created, based on main)
BLOCKERS: none
PREVIOUS ATTEMPTS (latest first):
  [failure/too_hard] ...summary...  (transcript: runs/...)
```

Плоский текстовый формат выбран намеренно: модели он дешевле сырого JSON и
его сложнее неверно распарсить. JSON-форма остаётся доступной
(`get_card_raw`) для инструментов, которым нужно работать с полями
программно.
