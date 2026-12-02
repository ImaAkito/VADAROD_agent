> Документ устарел (версия от 01.12). Актуальный контракт событий и адресов — `docs/ARCHITECTURE.md`, раздел 7.

# Контракт фронт ↔ агент (v2, API Vadarod)

Агент: `http://127.0.0.1:8000`, во фронте через прокси Vite — `/api/...`.
Банк-заглушка: `http://127.0.0.1:8001` (Swagger `/docs`) — эндпоинты по спецификации организаторов.

## Эндпоинты агента

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/chat` | Сообщение агенту → поток SSE. Тело: `{session_id, client_id, message, attachment?}` |
| POST | `/api/payments/{doc}/confirm?session_id=` | Явное «да» кнопкой → банк выдаёт SMS-код (платёж ещё НЕ отправлен) |
| POST | `/api/payments/{doc}/code` | `{session_id, code}` — ввод 6-значного кода → `POST /sign` (OTP_SMS). **Единственный путь отправки** |
| POST | `/api/payments/{doc}/decline?session_id=` | «Не отправлять» |
| GET | `/api/audit?session_id=&turn_id=` | Журнал аудита сессии (JSON) |
| GET | `/api/accounts?client_id=` | Счета и остатки для шапки |
| GET | `/api/clients` | Список синтетических клиентов (mock-ext) |
| POST/DELETE | `/api/faults` | Демо: `{target, status}` — следующий вызов банка вернёт 500/502/504 |
| POST | `/api/reset` | Сброс данных банка, сессий и журнала в памяти |

В чате «да» / «нет» / 6 цифр при ожидающем черновике обрабатывает **код**, а не модель (`agent/confirm.py`).

## События SSE

| type | поля | что показать |
|---|---|---|
| `session` | `session_id, client_id` | сохранить |
| `tool_call` / `tool_result` | `id, name, title, args` / `id, ok, summary` | панель «Ход работы» |
| `card` | `kind, data` | карточка (ниже) |
| `clarify` | `question, options[]` | вопрос + кнопки |
| `step` / `final` | `text` | текст агента (markdown: абзацы, `- `, `**`) |
| `sms` | `document_id, sms_text, sent_to, expires_in, attempts_left, amount, counterparty` | всплывающее SMS + окно ввода кода |
| `otp_error` | `document_id, attempts_left, message` | ошибка в окне кода; при 0 — закрыть |
| `payment_update` | `document` (`status`, `reference` или `declined: true`) | обновить карточку черновика |
| `error` | `message` | ошибка понятным языком |
| `done` | `turn_id` | разблокировать ввод, обновить журнал |

Кнопочные эндпоинты (`confirm/code/decline`) возвращают `{events: [...]}` с теми же `sms / otp_error / payment_update / final / error`.

## Карточки (`card.kind`)

У всех — `sources[]`: `{endpoint, params, http_status, request_id}` — какие вызовы API дали данные.

- **`accounts`** — `client{id,name,unp}, accounts[{iban, balance|null, error?}], total_known_balance, gaps[]`
- **`payments`** — `count, total, items[{document_id, date, amount, counterparty, counterparty_unp, counterparty_account, bank_bic, bank_name, purpose, from_account, status, reference, favorite}], filters{api, applied_by_agent}, data_source`
- **`payment_draft`** — поля платежа + `status ("Готов к подписанию"), status_note, warnings[{code, severity: block|danger|warning|info, message}], balance_before, balance_after, can_confirm, confirmation_text`
- **`forecast`** — `today, until, days_left, balance, scenario_known{remaining, verdict}, scenario_extrapolated{remaining, verdict, per_day, projected_outflow}, facts[], assumptions[], gaps[]`

## Журнал аудита (`logs/audit-YYYY-MM-DD.jsonl`)

Одна запись — одно событие: `ts, event_id, event, session_id, turn_id, client_id, …`.
События: `turn_started, llm_call, tool_call, tool_result, api_call (method, path, params, status, request_id, idempotency_key, ms), draft_prepared, confirmation_requested, confirmation_given (channel: button|chat_text), confirmation_declined, otp_issued (без кода), otp_failed, payment_signed (sign_type, status, reference), payment_sign_failed, clarification_asked, error, turn_finished`.
