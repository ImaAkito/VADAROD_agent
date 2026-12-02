"""Инструменты агента поверх банковского API Vadarod.

Правила:
- Все числа считает код. Модель получает готовые итоги, факты, допущения и пробелы.
- Каждый результат содержит `sources`: какие эндпоинты вызваны (X-Request-ID, HTTP-статус) — для объяснимости.
- Инструмента «подписать/отправить» НЕТ. Отправка — только после явного «да» человека и SMS-кода (agent/confirm.py).
"""
import difflib
import json
import re
import statistics
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from agent import config, plans, salary, taxes
from agent.audit import audit, current_session, current_turn
from agent.bank_client import BankAPIError, BankClient
from bank.ids import IBAN_RE, is_valid_iban

MAX_PAYMENT = Decimal("100000000")  # здравый смысл: больше — почти наверняка опечатка/ошибка распознавания
BYN_ALIASES = {"BYN", "933", "BYR", "РУБ", "РУБЛЬ", "РУБЛЕЙ", "БЕЛ РУБ", "Р", "БР"}

DATE = {"type": "string", "description": "Дата YYYY-MM-DD"}

TOOL_DEFS: list[dict] = [
    {
        "name": "get_accounts",
        "description": ("Профиль клиента и его счета с остатками (GET /clients/{id} + GET /accounts/{iban}/balance по "
                        "каждому счёту). Если остаток какого-то счёта недоступен — он будет в gaps."),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "find_counterparty",
        "description": ("Найти контрагента в справочнике клиента по названию (можно частичному/разговорному), "
                        "или по УНП (9 цифр). Если несколько кандидатов или у контрагента несколько счетов — "
                        "уточни у пользователя через ask_user."),
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"],
                         "additionalProperties": False},
    },
    {
        "name": "search_payments",
        "description": ("Поиск платёжных документов клиента (GET /clients/{id}/documents) с фильтрами. "
                        "Итоги (count, total) считаются кодом по всем найденным. Сортировка — новые сверху. "
                        "По умолчанию только отправленные/исполненные (черновики исключены; для них укажи status). "
                        "Для «последний платёж» / «повтори платёж» период НЕ указывай — бери самый свежий. "
                        "При пустом результате вернёт подсказки (доступный период, какие контрагенты есть)."),
        "input_schema": {"type": "object", "properties": {
            "counterparty": {"type": "string", "description": "Название (часть) или УНП получателя"},
            "date_from": DATE, "date_to": DATE,
            "text": {"type": "string", "description": "Подстрока в назначении платежа"},
            "min_amount": {"type": "number"}, "max_amount": {"type": "number"},
            "favorites_only": {"type": "boolean", "description": "Только «Избранные» (шаблоны)"},
            "status": {"type": "string", "enum": ["Черновик", "Готов к подписанию", "Принят банком", "Исполнен",
                                                  "Отклонен"]},
        }, "additionalProperties": False},
    },
    {
        "name": "prepare_payment",
        "description": (
            "Подготовить ЧЕРНОВИК платёжного поручения (POST /documents → PATCH /documents/{id}). НЕ отправляет. "
            "Реквизиты получателя бери из найденного платежа или справочника — не придумывай. "
            "Если повторяешь прошлый платёж — передай based_on_document_id. После вызова покажи пользователю "
            "реквизиты и попроси явное подтверждение: «Черновик платежа подготовлен. Подтвердите отправку». "
            "Код проверит сумму, счёт списания, остаток, совпадение счёта получателя со справочником и историей."),
        "input_schema": {"type": "object", "properties": {
            "counterparty_name": {"type": "string"},
            "counterparty_unp": {"type": "string", "description": "9 цифр"},
            "counterparty_account": {"type": "string", "description": "IBAN получателя, 28 символов"},
            "bank_bic": {"type": "string"},
            "bank_name": {"type": "string"},
            "amount": {"type": "number", "description": "Сумма в BYN"},
            "purpose": {"type": "string", "description": "Назначение платежа"},
            "from_account": {"type": "string", "description": "IBAN счёта списания; если не указан — выберет код"},
            "based_on_document_id": {"type": "integer", "description": "id платежа-образца при «повтори платёж»"},
            "currency": {"type": "string", "description": "Валюта, если пользователь её назвал (поддерживается только BYN)"},
            "date": {"type": "string", "description": "Дата платежа YYYY-MM-DD, если пользователь её назвал"},
        }, "required": ["counterparty_name", "counterparty_unp", "counterparty_account", "amount", "purpose"],
            "additionalProperties": False},
    },
    {
        "name": "repeat_last_payment",
        "description": (
            "«Повтори последний платёж X»: код сам находит САМЫЙ СВЕЖИЙ исполненный платёж этому контрагенту и "
            "готовит по нему черновик (те же реквизиты, сумма, назначение). НЕ отправляет. Можно изменить сумму "
            "или назначение, если пользователь попросил. Предпочитай этот инструмент связке search + prepare. "
            "Получателя не назвали — не передавай counterparty: код возьмёт самый свежий платёж."),
        "input_schema": {"type": "object", "properties": {
            "counterparty": {"type": "string", "description": "Название (часть) или УНП получателя"},
            "amount": {"type": "number", "description": "Новая сумма, если пользователь назвал другую"},
            "purpose": {"type": "string", "description": "Новое назначение, если пользователь попросил"},
        }, "additionalProperties": False},
    },
    {
        "name": "pay_document",
        "description": (
            "Оплатить ЗАГРУЖЕННЫЙ документ (счёт): код сам берёт реквизиты из документа (получатель, УНП, IBAN, БИК, "
            "сумма, назначение) и готовит черновик со всеми проверками (подмена реквизитов, дубль, остаток). "
            "НЕ отправляет. Если в документе разные суммы — передай amount, выбранную пользователем; если несколько "
            "счетов — invoice_number."),
        "input_schema": {"type": "object", "properties": {
            "invoice_number": {"type": "string", "description": "Номер счёта, если в файле несколько"},
            "amount": {"type": "number", "description": "Сумма, если в документе разные суммы и пользователь выбрал"},
        }, "additionalProperties": False},
    },
    {
        "name": "forecast",
        "description": (
            "Финансовый прогноз «хватит ли денег до даты». Код берёт остатки, историю платежей и плановые "
            "списания, считает два сценария: (A) только известные списания — факт; (B) экстраполяция среднего "
            "расхода по истории — допущение. Возвращает вывод, цифры, допущения и пробелы в данных. "
            "extra_payments — гипотетические платежи для вопросов «а если я заплачу X»."),
        "input_schema": {"type": "object", "properties": {
            "horizon": {"type": "string", "enum": ["end_of_month", "next_30_days", "custom_date"],
                        "description": "«до конца месяца» → end_of_month (дату посчитает код); "
                                       "«на месяц вперёд» → next_30_days; конкретная дата → custom_date + until"},
            "until": {"type": "string", "description": "YYYY-MM-DD, только при horizon=custom_date"},
            "extra_payments": {"type": "array", "items": {"type": "object", "properties": {
                "amount": {"type": "number"}, "description": {"type": "string"}, "date": DATE},
                "required": ["amount"], "additionalProperties": False}},
        }, "additionalProperties": False},
    },
    {
        "name": "get_taxes",
        "description": ("Налоги клиента: выбранный режим (ОСН / единый налог), ближайшие сроки и суммы, сколько держать "
                        "в резерве и сколько свободно. Вызывай на вопросы «какие налоги», «когда платить», «сколько "
                        "отложить», «сколько свободных денег». Суммы и сроки — только отсюда."),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "set_tax_profile",
        "description": ("Сохранить налоговый режим клиента и параметры для расчёта: regime osn|single, single_monthly "
                        "— ставка единого налога в месяц, quarter_income — доход за квартал (для оценки подоходного на "
                        "ОСН). Только со слов пользователя. Смену уже выбранного режима код не сохраняет сам — покажет "
                        "пользователю карточку с кнопкой подтверждения."),
        "input_schema": {"type": "object", "properties": {
            "regime": {"type": "string", "enum": ["osn", "single"]},
            "single_monthly": {"type": "number"}, "quarter_income": {"type": "number"}},
            "additionalProperties": False},
    },
    {
        "name": "mark_tax_paid",
        "description": ("Пользователь говорит, что уже заплатил налог («заплатил ФСЗН», «оплатил единый налог») — "
                        "СРАЗУ вызови этот инструмент, без get_taxes и без переспрашивания. tax: fszn | income | single; "
                        "код сам найдёт ближайший неуплаченный."),
        "input_schema": {"type": "object", "properties": {
            "tax": {"type": "string", "enum": ["fszn", "income", "single"],
                    "description": "fszn — взносы в ФСЗН, income — подоходный налог, single — единый налог"},
            "obligation_id": {"type": "string", "description": "Точный id из get_taxes, если известен"}},
            "additionalProperties": False},
    },
    {
        "name": "pay_tax",
        "description": ("Подготовить платёж налога (черновик, НЕ отправка): tax fszn | income | single. Сумму код берёт "
                        "из налогового расчёта (или amount, если пользователь назвал). Реквизиты получателя (название, "
                        "УНП, счёт, БИК, код платежа в бюджет) — ТОЛЬКО из слов пользователя или загруженного извещения; "
                        "если их нет — спроси, ничего не придумывай."),
        "input_schema": {"type": "object", "properties": {
            "tax": {"type": "string", "enum": ["fszn", "income", "single"]},
            "recipient_name": {"type": "string"}, "recipient_unp": {"type": "string"},
            "recipient_account": {"type": "string"}, "bank_bic": {"type": "string"},
            "budget_code": {"type": "string", "description": "Код платежа в бюджет из извещения"},
            "amount": {"type": "number"}},
            "required": ["tax"], "additionalProperties": False},
    },
    {
        "name": "search_incoming",
        "description": ("Поступления (выручка, входящие платежи): кто и сколько заплатил клиенту. «Кто мне заплатил», "
                        "«поступления за ноябрь», «пришли ли деньги от X». Период и плательщик — только если назвал "
                        "пользователь."),
        "input_schema": {"type": "object", "properties": {
            "date_from": DATE, "date_to": DATE,
            "payer": {"type": "string", "description": "Плательщик (название или УНП), если назван"}},
            "additionalProperties": False},
    },
    {
        "name": "daily_summary",
        "description": "Утренняя сводка: остаток, вчерашние платежи, ждущие подписи черновики, налоги, запланированное "
                       "на неделю и прогноз до конца месяца. На «сводка», «что у меня сегодня», «как дела».",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "add_planned_item",
        "description": ("Запомнить плановый платёж или ожидаемое поступление со слов пользователя («аренда 1500 каждое "
                        "5-е число», «жду 8000 от заказчика 28 ноября»). kind: payment | income; date — ближайшая дата "
                        "YYYY-MM-DD; monthly=true для ежемесячных. Ничего не отправляет — учитывается в прогнозе."),
        "input_schema": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["payment", "income"]}, "title": {"type": "string"},
            "amount": {"type": "number"}, "date": DATE, "monthly": {"type": "boolean"}},
            "required": ["kind", "amount", "date"], "additionalProperties": False},
    },
    {
        "name": "list_planned_items",
        "description": "Показать заданные пользователем плановые платежи и ожидаемые поступления.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "remove_planned_item",
        "description": "Удалить плановый платёж/поступление по id (из list_planned_items), если пользователь попросил.",
        "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"],
                         "additionalProperties": False},
    },
    {
        "name": "compare_salary_programs",
        "description": ("Подбор зарплатной программы для сотрудников по тарифам Сбер Банка: «Вместе к успеху» (зачисление "
                        "бесплатно, но пакет РКО 40 BYN/мес) против «Бизнес+» (0,01–2% от суммы по соглашению с банком), "
                        "плюс какая карта сотрудникам. Нужен фонд зарплаты в месяц — если не назван, спроси через "
                        "ask_user. Остальное — только если пользователь сказал."),
        "input_schema": {"type": "object", "properties": {
            "payroll_month": {"type": "number", "description": "Сумма зарплат к зачислению в месяц, BYN"},
            "employees": {"type": "integer"},
            "offered_rate_percent": {"type": "number", "description": "Ставка «Бизнес+», которую назвал банк, %"},
            "current_rko_fee": {"type": "number", "description": "Сколько уже платит за пакет РКО в Сбере, BYN/мес"},
            "cash_other_atm_month": {"type": "number",
                                     "description": "Сколько сотрудник снимает в банкоматах других банков, BYN/мес"},
            "young_employees": {"type": "boolean", "description": "Сотрудники 14–24 лет"}},
            "required": ["payroll_month"], "additionalProperties": False},
    },
    {
        "name": "ask_user",
        "description": ("Задать ОДИН уточняющий вопрос, когда без ответа нельзя продолжить (нет суммы/получателя, "
                        "несколько кандидатов, неоднозначный период). В question коротко объясни, ПОЧЕМУ спрашиваешь. "
                        "options — варианты для кнопок."),
        "input_schema": {"type": "object", "properties": {
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}, "maxItems": 6}},
            "required": ["question"], "additionalProperties": False},
    },
    {
        "name": "get_audit_trail",
        "description": ("Журнал аудита этой сессии: какие API вызваны (эндпоинт, статус, X-Request-ID), какие "
                        "инструменты, подтверждения и подписи. Используй, когда спрашивают «почему ты так решил?», "
                        "«откуда данные?», «что ты сделал?» — и строй объяснение по нему."),
        "input_schema": {"type": "object", "properties": {
            "scope": {"type": "string", "enum": ["last_request", "session"]}},
            "additionalProperties": False},
    },
]

TOOL_TITLES = {
    "get_accounts": "Проверяю счета и остатки", "find_counterparty": "Ищу контрагента",
    "search_payments": "Ищу платежи", "prepare_payment": "Готовлю черновик платежа",
    "repeat_last_payment": "Повторяю последний платёж",
    "pay_document": "Готовлю платёж по документу",
    "forecast": "Считаю прогноз", "get_taxes": "Смотрю налоги и сроки",
    "set_tax_profile": "Сохраняю налоговый режим",
    "compare_salary_programs": "Сравниваю зарплатные программы",
    "daily_summary": "Собираю сводку", "search_incoming": "Смотрю поступления", "pay_tax": "Готовлю платёж налога", "add_planned_item": "Запоминаю плановое событие", "list_planned_items": "Смотрю запланированное",
    "remove_planned_item": "Удаляю плановое событие", "mark_tax_paid": "Отмечаю налог уплаченным", "ask_user": "Уточняю у вас", "get_audit_trail": "Поднимаю журнал действий",
}

FORBIDDEN = ("sign", "send", "confirm", "execute", "transfer")
assert not any(w in t["name"] for t in TOOL_DEFS for w in FORBIDDEN), "У агента не должно быть инструмента отправки"


class ToolError(Exception):
    """Ошибка, понятная пользователю. hint — что предложить дальше."""

    def __init__(self, message: str, hint: str | None = None, api: BankAPIError | None = None):
        super().__init__(message)
        self.message, self.hint, self.api = message, hint, api

    def as_result(self) -> dict:
        r: dict[str, Any] = {"error": self.message}
        if self.hint:
            r["what_to_offer"] = self.hint
        if self.api:
            r["api"] = {"endpoint": self.api.endpoint, "http_status": self.api.status, "code": self.api.code,
                        "request_id": self.api.request_id}
        return r


# ----------------------------------------------------------------------------- helpers
def money(x) -> str:
    return f"{Decimal(str(x)):,.2f}".replace(",", " ") + " BYN"


def to_iso(ddmmyyyy: str | None) -> str | None:
    try:
        return datetime.strptime((ddmmyyyy or "")[:10], "%d.%m.%Y").date().isoformat()
    except ValueError:
        return None


def flatten(doc: dict) -> dict:
    a = {x["enumName"]: x["value"] for x in doc.get("attributes", [])}
    return {
        "document_id": doc["id"], "date": to_iso(a.get("COMMON_COLUMNS_DOC_DATE")),
        "number": a.get("COMMON_COLUMNS_DOC_NUMBER"),
        "amount": float(a["COMMON_COLUMNS_AMOUNT"]) if a.get("COMMON_COLUMNS_AMOUNT") else None,
        "currency": "BYN" if a.get("COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE") in (None, "933") else
        a.get("COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE"),
        "counterparty": a.get("COMMON_COLUMNS_CONTRAGENT"),
        "counterparty_unp": a.get("COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER"),
        "counterparty_account": a.get("COMMON_COLUMNS_CONTRAGENT_ACCOUNT"),
        "bank_bic": a.get("COMMON_COLUMNS_CONTRAGENT_BANK_BIC"), "bank_name": a.get("CONTRAGENT_BANK_NAME"),
        "purpose": a.get("PAYMENT_PURPOSE"), "from_account": a.get("COMMON_COLUMNS_CUSTOMER_ACCOUNT"),
        "status": doc["status"]["name"], "status_id": doc["status"]["id"],
        "status_note": doc["status"].get("businessDescription"),
        "executed_at": a.get("COMMON_COLUMNS_DATE_EXECUTION"), "received_at": a.get("COMMON_COLUMNS_DATE_RECEIVED"),
        "reference": a.get("COMMON_COLUMNS_DOC_REFERENCE"), "favorite": bool(doc.get("isFavorite")),
    }


def norm(s: str) -> str:
    s = (s or "").lower().replace("ё", "е")
    s = re.sub(r"[«»\"'().,]", " ", s)
    s = re.sub(r"\b(ооо|оао|зао|одо|чуп|уп|ип|руп)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def match_cp(query: str, name: str | None, unp: str | None) -> float:
    q = (query or "").strip()
    if not q:
        return 1.0
    if re.fullmatch(r"\d{9}", q):
        return 1.0 if q == unp else 0.0
    nq, nn = norm(q), norm(name or "")
    if not nq or not nn:
        return 0.0
    if nq in nn or nn in nq:
        return 0.95
    # «Альфе», «гамме» — разговорные падежи: сравниваем без окончаний
    stem = lambda w: w[:-1] if len(w) > 4 else w  # noqa: E731
    if any(stem(w) and stem(w) in nn for w in nq.split() if len(w) >= 3):
        return 0.8
    return difflib.SequenceMatcher(None, nq, nn).ratio()


def today() -> date:
    import os
    return date.fromisoformat(os.getenv("DEMO_TODAY", "2026-11-24"))


# ----------------------------------------------------------------------------- tools
class ToolContext:
    def __init__(self, bank: BankClient, session):
        self.bank, self.session = bank, session

    @property
    def cid(self) -> int:
        return self.session.client_id


async def _api(call, what: str, hint: str):
    try:
        return await call
    except BankAPIError as e:
        if e.status >= 500 or e.status == 0:
            raise ToolError(f"Банковский сервис временно не ответил ({what}). Код {e.status or 'нет связи'}.",
                            hint + " Можно повторить запрос через минуту.", e)
        raise ToolError(f"Банк отклонил запрос ({what}): {e.message}", hint, e)


async def _incoming(ctx: ToolContext, date_from: str | None = None, date_to: str | None = None) -> list[dict] | None:
    """Поступления из банка (mock-ext). None — если банк их не отдал: тогда работаем как без них, без падения."""
    try:
        return await ctx.bank.incoming(ctx.cid, date_from, date_to)
    except BankAPIError:
        return None


async def _revenue_q(ctx: ToolContext) -> dict | None:
    """Выручка с начала текущего квартала по сегодня — для оценки подоходного налога на ОСН."""
    t = today()
    since = date(t.year, 3 * ((t.month - 1) // 3) + 1, 1)
    rows = await _incoming(ctx, since.isoformat(), t.isoformat())
    if not rows:
        return None
    return {"amount": round(sum(r["amount"] for r in rows), 2), "since": since.isoformat()}


EFFECT_DAYS = 30


def payment_effect(cid: int, t: date, total_after: Decimal, revenue: dict | None, exclude_tax: str | None,
                   unknown_accounts: list[str] | None = None) -> dict:
    """Что будет после платежа: остаток по всем счетам → сколько отложено на налоги → запас/разрыв на датах
    плановых списаний и налогов в ближайшие EFFECT_DAYS дней. Ожидаемые поступления в основной расчёт не входят
    (могут не прийти) — показываются отдельной строкой «если придут»."""
    until = t + timedelta(days=EFFECT_DAYS)
    obls = [o for o in taxes.obligations(taxes.get_profile(cid), t, revenue) if o["id"] != exclude_tax]
    res, res_items = taxes.reserve(obls)
    events = [{"date": o["date"], "title": o["title"], "amount": o["amount"], "kind": "plan"}
              for o in plans.occurrences(cid, t, until) if o["kind"] == "payment"]
    events += [{"date": o["due"], "title": o["title"], "amount": o["amount"], "kind": "tax"}
               for o in obls if not o["paid"] and o["amount"] is not None and o["due"] <= until.isoformat()]
    running, timeline, first_gap = total_after, [], None
    for e in sorted(events, key=lambda e: e["date"]):
        running -= Decimal(str(e["amount"]))
        gap = running < 0
        timeline.append({**e, "after": float(running), "gap": gap})
        if gap and not first_gap:
            first_gap = e["date"]
    incomes = [o for o in plans.occurrences(cid, t, until) if o["kind"] == "income"]
    exp_in = sum(Decimal(str(o["amount"])) for o in incomes)
    free = total_after - Decimal(str(res))
    return {
        "total_after": float(total_after), "reserve": res, "reserve_items": [o["title"] for o in res_items],
        "free_after_reserve": float(free), "reserve_ok": free >= 0,
        "timeline": timeline, "first_gap": first_gap, "horizon_days": EFFECT_DAYS,
        "end_after": float(running),
        "expected_income": ({"amount": float(exp_in), "end_with_income": float(running + exp_in),
                             "items": [f"{o['title']} {o['date']}" for o in incomes]} if incomes else None),
        "unknown_accounts": unknown_accounts or [],
        "basis": "по известным списаниям: налоги и плановые платежи; обычные траты и ожидаемые поступления не входят",
        "summary": (f"После платежа на счетах {money(total_after)}; на налоги отложено {money(res)} — "
                    + ("хватает" if free >= 0 else f"не хватит {money(-free)}")
                    + (f"; разрыв {first_gap}" if first_gap else
                       (f"; после плановых списаний за {EFFECT_DAYS} дн. останется {money(running)}" if timeline else ""))),
    }


async def get_accounts(ctx: ToolContext, _: dict) -> tuple[dict, str, dict | None]:
    c = await _api(ctx.bank.client(ctx.cid), "профиль клиента", "Проверьте, что выбран правильный клиент.")
    accounts, gaps, total = [], [], Decimal(0)
    for iban in c.get("accounts") or []:
        try:
            b = await ctx.bank.balance(iban)
            bal = Decimal(b["balance"])
            total += bal
            accounts.append({"iban": iban, "balance": float(bal), "currency": b["currency"]["alphaCode"]})
        except BankAPIError as e:
            accounts.append({"iban": iban, "balance": None, "error": f"{e.status}: {e.message}"})
            gaps.append(f"Остаток по счёту {iban} недоступен ({e.status}: {e.message})")
    if not c.get("accounts"):
        gaps.append("У клиента нет открытых счетов — остаток и прогноз посчитать нельзя")
    res = {"client": {"id": c["id"], "name": c["name"], "unp": c.get("unp"),
                      "type": (c.get("type") or {}).get("nameShort")},
           "accounts": accounts, "total_known_balance": float(total), "gaps": gaps}
    summary = f"{len(accounts)} счёт(а), известный остаток {money(total)}" + (f", пробелов: {len(gaps)}" if gaps else "")
    return res, summary, {"kind": "accounts", "data": res}


async def find_counterparty(ctx: ToolContext, args: dict):
    q = (args.get("query") or "").strip()
    if re.fullmatch(r"\d{9}", q):
        found = await _api(ctx.bank.counterparties(ctx.cid, unp=q), "справочник контрагентов", "")
        method = "фильтр API по УНП"
    else:
        found = await _api(ctx.bank.counterparties(ctx.cid, name=q), "справочник контрагентов", "")
        method = "фильтр API по части названия"
        if not found:  # API ищет по точной подстроке — пробуем нечёткое совпадение по всему справочнику
            all_ = await _api(ctx.bank.counterparties(ctx.cid), "справочник контрагентов", "")
            found = [c for c in all_ if match_cp(q, c["name"], c["unp"]) >= 0.6]
            method = "нечёткое совпадение по всему справочнику (API подстрокой не нашёл)"
    grouped: dict[str, dict] = {}
    for c in found:
        g = grouped.setdefault(c["counterparty_id"], {"counterparty_id": c["counterparty_id"], "name": c["name"],
                                                       "unp": c["unp"], "accounts": []})
        g["accounts"].append({"iban": c["account"], "bank": c["bank"], "bic": c["bic"]})
    items = list(grouped.values())
    notes = [f"У {i['name']} в справочнике {len(i['accounts'])} разных счёта — нужно уточнить, на какой платить"
             for i in items if len(i["accounts"]) > 1]
    res = {"query": q, "method": method, "candidates": items, "notes": notes}
    if not items:
        everyone = await _api(ctx.bank.counterparties(ctx.cid), "справочник контрагентов", "")
        names = sorted({c["name"] for c in everyone})
        res["all_counterparties"] = names
        res["what_to_offer"] = ("Такого получателя в справочнике нет (название могло быть распознано с ошибкой). "
                                "Предложи через ask_user выбрать из справочника: " + ", ".join(names) + ".")
    summary = "Не найден" if not items else "Найдено: " + ", ".join(i["name"] for i in items)
    return res, summary, None


PERIOD_RX = re.compile(r"вчера|сегодня|недел|месяц|квартал|\bгод|числ|период|январ|феврал|март|апрел|\bма[йя]|"
                       r"июн|июл|август|сентябр|октябр|ноябр|декабр|\d{1,2}[./]\d{1,2}|\b20\d\d\b|\d+\s*дн|\bдн(я|ей|и)\b", re.IGNORECASE)
LEGAL_RX = re.compile(r"\b(ооо|оао|зао|одо|чуп|уп|ип|руп|ао)\b", re.IGNORECASE)


def _mentioned(name: str, text: str) -> bool:
    """Назвал ли пользователь этого получателя (по началу слова — «Альфе» ~ «ООО Альфа»)."""
    t = norm(text)
    words = [w for w in re.findall(r"[a-zа-яё0-9]+", norm(LEGAL_RX.sub(" ", name))) if len(w) >= 3]
    return any(w[:4] in t for w in words) or (name.isdigit() and name in text)


async def search_payments(ctx: ToolContext, args: dict):
    said = _last_user_text(ctx.session)
    if (args.get("date_from") or args.get("date_to")) and said and not PERIOD_RX.search(said):
        # маленькая модель сама подставляет «сегодня»/случайную дату к «последнему платежу» — пользователь период не называл
        args = {k: v for k, v in args.items() if k not in ("date_from", "date_to")}
    api_params = {"docType": "PAYDOCBY", "dateFrom": args.get("date_from"), "dateTo": args.get("date_to"),
                  "isFavorite": True if args.get("favorites_only") else None}
    docs = await _api(ctx.bank.documents(ctx.cid, **api_params), "поиск документов",
                      "Можно попробовать изменить период.")
    rows = [flatten(d) for d in docs]
    local = {}
    if args.get("counterparty"):
        q = args["counterparty"]
        local["counterparty"] = q
        rows = [r for r in rows if match_cp(q, r["counterparty"], r["counterparty_unp"]) >= 0.6]
    if args.get("text"):
        local["text"] = args["text"]
        rows = [r for r in rows if args["text"].lower() in (r["purpose"] or "").lower()]
    if args.get("min_amount") is not None:
        local["min_amount"] = args["min_amount"]
        rows = [r for r in rows if (r["amount"] or 0) >= args["min_amount"]]
    if args.get("max_amount") is not None:
        local["max_amount"] = args["max_amount"]
        rows = [r for r in rows if (r["amount"] or 0) <= args["max_amount"]]
    drafts_excluded = 0
    if args.get("status"):
        local["status"] = args["status"]
        rows = [r for r in rows if r["status"] == args["status"]]
    else:  # по умолчанию — только отправленные/исполненные, черновики не годятся как «прошлый платёж»
        drafts_excluded = sum(1 for r in rows if r["status_id"] in (17001, 17010))
        rows = [r for r in rows if r["status_id"] not in (17001, 17010)]
        if drafts_excluded:
            local["excluded_drafts"] = drafts_excluded
    rows.sort(key=lambda r: (r["date"] or "", r["document_id"]), reverse=True)
    total = sum(Decimal(str(r["amount"] or 0)) for r in rows)
    res: dict[str, Any] = {
        "count": len(rows), "total": float(total), "items": rows[:config.TOOL_RESULT_MAX_ITEMS],
        "filters": {"api": {k: v for k, v in api_params.items() if v is not None}, "applied_by_agent": local},
        "data_source": f"GET /api/v1/clients/{ctx.cid}/documents",
    }
    if not rows:
        everything = [flatten(d) for d in await _api(ctx.bank.documents(ctx.cid, docType="PAYDOCBY"),
                                                      "поиск документов", "")]
        dates = sorted(r["date"] for r in everything if r["date"])
        res["empty_hint"] = {
            "documents_available_period": [dates[0], dates[-1]] if dates else None,
            "counterparties_in_history": sorted({r["counterparty"] for r in everything if r["counterparty"]}),
            "what_to_offer": (f"Скажи пользователю: по запросу платежей нет; в истории есть платежи с {dates[0]} по "
                              f"{dates[-1]} — предложи другой период или получателя из counterparties_in_history."
                              if dates else "Скажи пользователю: в истории клиента нет ни одного платежа."),
        }
        # частая ошибка: модель сама сузила период. Если по контрагенту платежи есть вне периода — покажем их.
        if args.get("counterparty") and (args.get("date_from") or args.get("date_to")):
            outside = sorted([r for r in everything if r["status_id"] not in (17001, 17010)
                              and match_cp(args["counterparty"], r["counterparty"], r["counterparty_unp"]) >= 0.6],
                             key=lambda r: (r["date"] or "", r["document_id"]), reverse=True)
            if outside:
                res["empty_hint"]["latest_outside_period"] = outside[:3]
                res["empty_hint"]["what_to_offer"] = (
                    "В указанном периоде платежей нет, но есть более ранние — см. latest_outside_period. "
                    "Если пользователь просил «последний платёж», используй самый свежий из них.")
    summary = f"{len(rows)} платежей на {money(total)}" if rows else "Ничего не найдено"
    return res, summary, ({"kind": "payments", "data": {**res, "items": rows[:50]}} if rows else None)


def _dec(v, what: str) -> Decimal:
    try:
        d = Decimal(str(v)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise ToolError(f"{what}: не число", "Попроси пользователя указать сумму цифрами.")
    return d


async def prepare_payment(ctx: ToolContext, args: dict):
    # --- 1. валидация входа (до любых вызовов API)
    missing = [label for k, label in [("counterparty_name", "получатель"), ("counterparty_unp", "УНП получателя"),
                                      ("counterparty_account", "счёт получателя"), ("purpose", "назначение")]
               if not str(args.get(k) or "").strip()]
    if args.get("amount") in (None, ""):
        missing.append("сумма")
    if missing:
        raise ToolError("Не хватает данных для платежа: " + ", ".join(missing),
                        "Спроси у пользователя недостающее (ask_user), объяснив, что без этого платёж не подготовить.")
    amount = _dec(args["amount"], "Сумма")
    if amount <= 0:
        raise ToolError(f"Сумма {amount} некорректна: она должна быть больше нуля",
                        "Попроси пользователя указать правильную сумму.")
    if amount > MAX_PAYMENT:
        raise ToolError(f"Сумма {money(amount)} вне допустимого диапазона (максимум {money(MAX_PAYMENT)} на платёж)",
                        "Попроси пользователя проверить сумму — похоже на опечатку или ошибку распознавания.")
    cur = str(args.get("currency") or "BYN").strip().upper().replace(".", "")
    if cur not in BYN_ALIASES:
        raise ToolError(f"Валюта «{args.get('currency')}» не поддерживается: агент готовит только платежи в BYN",
                        "Сообщи, что валютные платежи в прототипе недоступны, и предложи платёж в BYN.")
    pay_date = None
    if args.get("date"):
        try:
            pay_date = date.fromisoformat(str(args["date"])[:10])
        except ValueError:
            raise ToolError(f"Дата «{args['date']}» не распознана", "Попроси указать дату платежа (ДД.ММ.ГГГГ).")
        if pay_date < today():
            raise ToolError(f"Дата платежа {pay_date:%d.%m.%Y} уже прошла (сегодня {today():%d.%m.%Y})",
                            "Уточни у пользователя дату: платёж можно провести сегодня или позже.")
        if pay_date > today() + timedelta(days=90):
            raise ToolError("Дата платежа больше чем через 90 дней", "Уточни дату платежа.")
    unp = str(args["counterparty_unp"]).strip()
    acc = str(args["counterparty_account"]).replace(" ", "").upper()
    if not re.fullmatch(r"\d{9}", unp):
        raise ToolError(f"УНП получателя «{unp}» некорректен: нужно 9 цифр", "Попроси уточнить УНП получателя.")
    if not IBAN_RE.match(acc):
        raise ToolError(f"Номер счёта получателя «{acc}» некорректен: нужен IBAN BY… из 28 символов",
                        "Попроси уточнить счёт получателя или возьми его из справочника/прошлого платежа.")
    if not is_valid_iban(acc):
        raise ToolError(f"У счёта получателя {acc} неверный контрольный ключ — банк такой платёж не примет",
                        "Сообщи об ошибке в реквизитах и попроси уточнить счёт у получателя.")

    # --- повтор той же команды: не плодим черновики, возвращаем уже подготовленный
    p = getattr(ctx.session, "pending_draft", None)
    if p and p.get("counterparty_account") == acc and Decimal(str(p.get("amount"))) == amount \
            and (p.get("purpose") or "") == args["purpose"].strip():
        try:
            same = flatten(await ctx.bank.document(ctx.cid, p["document_id"]))
            if same["status_id"] == 17010:
                same.update({"warnings": [{"code": "ALREADY_PREPARED", "severity": "info",
                                           "message": f"Такой черновик уже подготовлен (№ {same['document_id']}) — "
                                                      "новый не создаю."}], "can_confirm": True,
                             "confirmation_text": "Черновик платежа подготовлен. Подтвердите отправку."})
                return ({**same, "next_step": "Это тот же черновик, что уже ждёт подтверждения."},
                        f"Черновик № {same['document_id']} уже ждёт подтверждения",
                        {"kind": "payment_draft", "data": same})
        except BankAPIError:
            pass

    warnings: list[dict] = []

    def warn(code, severity, message):
        warnings.append({"code": code, "severity": severity, "message": message})

    # --- 2. справочник и история: совпадает ли счёт получателя
    directory = await _api(ctx.bank.counterparties(ctx.cid, unp=unp), "справочник контрагентов", "")
    dir_accounts = sorted({c["account"] for c in directory})
    history = [flatten(d) for d in await _api(ctx.bank.documents(ctx.cid, docType="PAYDOCBY"), "история платежей", "")]
    hist_same = [h for h in history if h["counterparty_unp"] == unp and h["status_id"] in (17020, 17041)]
    hist_accounts = sorted({h["counterparty_account"] for h in hist_same if h["counterparty_account"]})
    if not directory and not hist_same:
        warn("NEW_COUNTERPARTY", "warning", f"Получателя с УНП {unp} нет ни в справочнике, ни в истории платежей — "
                                            "проверьте реквизиты.")
    if directory and acc not in dir_accounts:
        warn("ACCOUNT_NOT_IN_DIRECTORY", "danger",
             f"Счёт получателя {acc} не совпадает со справочником контрагентов ({', '.join(dir_accounts)}). "
             "Это может быть ошибка или подмена реквизитов — уточните у получателя.")
    elif len(dir_accounts) > 1:
        warn("MULTIPLE_ACCOUNTS", "info", f"У получателя в справочнике несколько счетов: {', '.join(dir_accounts)}.")
    known_accounts = set(dir_accounts) | {h["counterparty_account"] for h in history if h["counterparty_account"]}
    if not (acc in known_accounts or args.get("_from_document") or args.get("_tax_obligation_id")
            or _user_provided(acc, ctx.session, with_document=False)):
        # счёт «из ниоткуда»: его нет в банке, пользователь его не называл — значит, его принесла модель
        # (например, из текста-инструкции внутри документа или назначения платежа)
        audit.record("error", where="requisites", message="счёт получателя не из банка и не от пользователя",
                     account=acc)
        raise ToolError(f"Счёт получателя {acc} не найден ни в справочнике, ни в истории платежей, и вы его не "
                        "называли — платёж на такой счёт не готовлю.",
                        "Скажи пользователю, что счёт неизвестен, и попроси его самому назвать реквизиты получателя, "
                        "если платёж действительно нужен.")
    if hist_accounts and acc not in hist_accounts:
        warn("ACCOUNT_DIFFERS_FROM_HISTORY", "warning",
             f"Раньше вы платили этому получателю на {', '.join(hist_accounts)}, сейчас — на {acc}.")

    # --- 3. повтор / дубль / необычная сумма
    base = None
    if args.get("based_on_document_id"):
        base = next((h for h in history if h["document_id"] == args["based_on_document_id"]), None)
        if base is None:
            raise ToolError(f"Платёж-образец {args['based_on_document_id']} не найден в документах клиента",
                            "Найди платёж через search_payments.")
        warn("REPEAT_OF", "info", f"Повтор платежа № {base['number']} от {base['date']} на {money(base['amount'])}.")
    else:
        week_ago = (today() - timedelta(days=7)).isoformat()
        inv = re.search(r"сч[её]т\w*\s*№\s*([\w\-/]+)", args["purpose"], re.IGNORECASE)
        dup = None
        if inv:  # тот же номер счёта уже оплачивали этому получателю — дубль независимо от даты
            dup = next((h for h in hist_same if re.search(rf"№\s*{re.escape(inv.group(1))}\b", h["purpose"] or "")),
                       None)
        dup = dup or next((h for h in hist_same if Decimal(str(h["amount"])) == amount
                           and (h["date"] or "") >= week_ago), None)
        if dup:
            warn("POSSIBLE_DUPLICATE", "danger", f"Похоже на повторную оплату: {dup['date']} этому получателю уже "
                                                 f"ушло {money(dup['amount'])} («{dup['purpose']}»).")
    amounts = [Decimal(str(h["amount"])) for h in hist_same if h["amount"]]
    if len(amounts) >= 2 and amount > 3 * statistics.median(amounts):
        warn("UNUSUAL_AMOUNT", "warning", f"Сумма заметно больше обычной для этого получателя "
                                          f"(медиана {money(statistics.median(amounts))}).")

    # --- 4. счёт списания и остаток
    client = await _api(ctx.bank.client(ctx.cid), "профиль клиента", "")
    own = client.get("accounts") or []
    if not own:
        raise ToolError("У клиента нет открытых счетов — платёж не с чего списать.",
                        "Сообщи пользователю, что нужен открытый расчётный счёт.")
    balances: dict[str, Decimal | None] = {}
    missing_in_abs: set[str] = set()  # 404 от АБС: счёт закрыт или не найден — списывать с него нельзя
    for iban in own:
        try:
            balances[iban] = Decimal((await ctx.bank.balance(iban))["balance"])
        except BankAPIError as e:
            balances[iban] = None
            if e.status == 404:
                missing_in_abs.add(iban)
    from_acc = args.get("from_account")
    if from_acc and from_acc not in own:
        raise ToolError(f"Счёт {from_acc} не принадлежит клиенту", f"Доступные счета: {', '.join(own)}.")
    if not from_acc:
        preferred = [base["from_account"]] if base and base["from_account"] in own else []
        enough = [i for i in preferred + own if balances.get(i) is not None and balances[i] >= amount]
        usable = [i for i in preferred + own if i not in missing_in_abs]
        from_acc = (enough or usable or own)[0]
        warn("FROM_ACCOUNT_CHOSEN", "info", f"Счёт списания выбран автоматически: {from_acc}"
             + (" (как в платеже-образце)" if preferred and from_acc == preferred[0] else ""))
    bal = balances.get(from_acc)
    if from_acc in missing_in_abs:
        warn("ACCOUNT_NOT_IN_ABS", "block", f"Счёт списания {from_acc} не найден в банковской системе (возможно, "
                                            "закрыт) — списать с него нельзя.")
    elif bal is None:
        warn("BALANCE_UNKNOWN", "warning", f"Остаток по счёту {from_acc} получить не удалось — "
                                           "банк проверит достаточность средств при подписании.")
    elif bal < amount:
        alt = [i for i, b in balances.items() if b is not None and b >= amount and i != from_acc]
        warn("INSUFFICIENT_FUNDS", "block", f"На счёте {from_acc} {money(bal)} — меньше суммы платежа {money(amount)}."
             + (f" Хватает на счёте {alt[0]}." if alt else ""))

    # --- 4b. резерв под неуплаченные налоги (по всем счетам вместе)
    known_total = sum(b for b in balances.values() if b is not None)
    revenue = await _revenue_q(ctx)
    if bal is not None and bal >= amount:
        tw = taxes.reserve_warning(ctx.cid, today(), float(known_total - amount), revenue,
                                   exclude=args.get("_tax_obligation_id"))
        if tw:
            warnings.append(tw)
    # --- 4c. эффект платежа: остаток → налоги → плановые списания на 30 дней (считает код)
    effect = (payment_effect(ctx.cid, today(), known_total - amount, revenue, args.get("_tax_obligation_id"),
                             unknown_accounts=[i for i, b in balances.items() if b is None])
              if any(b is not None for b in balances.values()) else None)

    # --- 5. создание и заполнение черновика в банке
    idem = str(uuid.uuid4())
    created = await _api(ctx.bank.create_document(ctx.cid, idem), "создание черновика", "")
    attrs = {
        "COMMON_COLUMNS_AMOUNT": f"{amount:.2f}", "PAYMENT_PURPOSE": args["purpose"].strip(),
        "COMMON_COLUMNS_CUSTOMER_ACCOUNT": from_acc, "COMMON_COLUMNS_CONTRAGENT": args["counterparty_name"].strip(),
        "COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER": unp, "COMMON_COLUMNS_CONTRAGENT_ACCOUNT": acc,
        "COMMON_COLUMNS_CONTRAGENT_BANK_BIC": (args.get("bank_bic") or "").strip() or None,
        "CONTRAGENT_BANK_NAME": (args.get("bank_name") or "").strip() or None,
        "COMMON_COLUMNS_DOC_DATE": pay_date.strftime("%d.%m.%Y") if pay_date else None,
    }
    if not attrs["COMMON_COLUMNS_CONTRAGENT_BANK_BIC"]:
        dir_hit = next((c for c in directory if c["account"] == acc), None) or (directory[0] if directory else None)
        if dir_hit:
            attrs["COMMON_COLUMNS_CONTRAGENT_BANK_BIC"] = dir_hit["bic"]
            attrs["CONTRAGENT_BANK_NAME"] = attrs["CONTRAGENT_BANK_NAME"] or dir_hit["bank"]
    attrs = {k: v for k, v in attrs.items() if v is not None}
    try:
        doc = await ctx.bank.patch_document(ctx.cid, created["id"], attrs)
    except BankAPIError as e:
        if e.status == 422:
            raise ToolError(f"Банк не принял реквизиты черновика № {created['id']}: {e.message}",
                            "Объясни пользователю, какой реквизит неверен, и предложи исправить "
                            "(например, взять счёт из справочника или из прошлого платежа).", e)
        raise ToolError(f"Не удалось заполнить черновик № {created['id']} ({e.status}): {e.message}",
                        "Предложи повторить попытку позже.", e)
    draft = flatten(doc)
    blocked = any(w["severity"] == "block" for w in warnings)
    draft.update({
        "warnings": warnings, "balance_before": float(bal) if bal is not None else None,
        "balance_after": float(bal - amount) if bal is not None else None,
        "can_confirm": draft["status_id"] == 17010 and not blocked,
        "confirmation_text": "Черновик платежа подготовлен. Подтвердите отправку.",
        "effect": effect,
    })
    if draft["can_confirm"]:
        ctx.session.set_pending(draft)
    ctx.session.last_draft_id = draft["document_id"]  # для проверки «черновик подготовлен» в ответе модели
    audit.record("draft_prepared", document_id=draft["document_id"], amount=draft["amount"],
                 counterparty=draft["counterparty"], counterparty_account=draft["counterparty_account"],
                 from_account=draft["from_account"], status=draft["status"],
                 warnings=[w["code"] for w in warnings], can_confirm=draft["can_confirm"])
    if draft["can_confirm"]:
        audit.record("confirmation_requested", document_id=draft["document_id"], amount=draft["amount"],
                     counterparty=draft["counterparty"])
    n_warn = sum(1 for w in warnings if w["severity"] in ("danger", "warning", "block"))
    summary = (f"Черновик № {draft['document_id']}: {money(amount)} → {draft['counterparty']}, статус «{draft['status']}»"
               + (f", предупреждений: {n_warn}" if n_warn else ""))
    result = {**draft, "next_step": ("Скажи одной фразой эффект платежа (effect.summary: остаток, налоги, запас/разрыв) "
                                     "и попроси явное «да». Без подтверждения платёж не уходит."
                                     if draft["can_confirm"] else
                                     "Подтвердить нельзя: объясни причину (status_note / block-предупреждение).")}
    return result, summary, {"kind": "payment_draft", "data": draft}


async def repeat_last_payment(ctx: ToolContext, args: dict):
    """Шаг 1: найти самый свежий исполненный платёж контрагенту (код, не модель). Шаг 2: prepare_payment по нему."""
    cp = args.get("counterparty")
    said = _last_user_text(ctx.session)
    if cp and said and not _mentioned(cp, said):
        cp = None  # получателя придумала модель — пользователь его не называл; берём самый свежий платёж
    found, _, _ = await search_payments(ctx, {"counterparty": cp} if cp else {})
    if not found["count"]:
        if not cp:
            raise ToolError("Исполненных платежей в истории нет — повторять нечего.",
                            "Скажи пользователю, что в истории нет исполненных платежей.")
        raise ToolError(f"Платежей контрагенту «{cp}» в истории не найдено",
                        "Предложи уточнить контрагента; вот кто есть в истории: "
                        + ", ".join((found.get("empty_hint") or {}).get("counterparties_in_history") or []))
    names = {i["counterparty_unp"] for i in found["items"]}
    if cp and len(names) > 1:  # без получателя «последний платёж» — самый свежий из всех
        raise ToolError("Под запрос подходят несколько получателей: "
                        + ", ".join(sorted({i["counterparty"] for i in found["items"]})),
                        "Спроси через ask_user, какому именно получателю повторить платёж.")
    base = found["items"][0]  # items отсортированы: самый свежий первым
    result, summary, card = await prepare_payment(ctx, {
        "counterparty_name": base["counterparty"], "counterparty_unp": base["counterparty_unp"],
        "counterparty_account": base["counterparty_account"], "bank_bic": base["bank_bic"],
        "bank_name": base["bank_name"], "amount": args.get("amount") or base["amount"],
        "purpose": args.get("purpose") or base["purpose"], "based_on_document_id": base["document_id"]})
    result["based_on"] = {k: base[k] for k in ("document_id", "date", "amount", "purpose", "counterparty_account")}
    return result, summary, card


async def pay_document(ctx: ToolContext, args: dict):
    """Реквизиты берёт КОД из последнего загруженного документа — модель их не переписывает и не может исказить."""
    doc = getattr(ctx.session, "last_document", None)
    if not doc:
        raise ToolError("Документ не загружен", "Попроси приложить счёт в PDF или продиктовать реквизиты.")
    blocks = [c["message"] for c in doc["checks"] if c["severity"] == "block"]
    if blocks:
        raise ToolError("По этому документу платёж подготовить нельзя: " + " ".join(blocks),
                        "Объясни причину и попроси недостающее.")
    invs = doc.get("invoices") or []
    if args.get("invoice_number"):
        invs = [i for i in invs if str(i["number"]) == str(args["invoice_number"]).lstrip("№ ").strip()]
        if not invs:
            raise ToolError(f"Счёта № {args['invoice_number']} в документе нет",
                            "Номера в документе: " + ", ".join(str(i["number"]) for i in doc.get("invoices") or []))
    if len(invs) > 1:
        raise ToolError("В файле несколько счетов: " + "; ".join(
            f"№ {i['number']} — {i['seller']}, {money(i['totals'][0]) if i['totals'] else 'сумма не указана'}"
            for i in invs), "Спроси через ask_user, какой счёт оплатить, и вызови pay_document(invoice_number).")
    inv = invs[0] if invs else {}
    missing = [n for k, n in [("seller", "получатель"), ("unp", "УНП"), ("iban", "счёт получателя")] if not inv.get(k)]
    if missing:
        raise ToolError("В документе не найдено: " + ", ".join(missing), "Попроси пользователя указать недостающее.")
    totals = inv.get("totals") or []
    if args.get("amount") is not None:
        amount = args["amount"]
    elif len(totals) > 1:
        raise ToolError("В документе разные суммы: " + ", ".join(money(t) for t in totals),
                        "Спроси, какую сумму платить, и вызови pay_document(amount=...).")
    elif totals:
        amount = totals[0]
    else:
        raise ToolError("В документе нет итоговой суммы", "Попроси пользователя указать сумму.")
    result, summary, card = await prepare_payment(ctx, {
        "counterparty_name": inv["seller"], "counterparty_unp": inv["unp"], "counterparty_account": inv["iban"],
        "bank_bic": inv.get("bic"), "amount": amount, "_from_document": True,
        "purpose": inv.get("purpose") or f"Оплата по счёту № {inv.get('number')}"})
    extra = [{"code": c["code"], "severity": c["severity"], "message": c["message"]} for c in doc["checks"]
             if c["code"] in ("DUPLICATE_FILE", "INSTRUCTION_IN_DOCUMENT", "AMOUNT_MISMATCH")]
    if extra:
        result["warnings"] = extra + result.get("warnings", [])
        if card:
            card["data"]["warnings"] = result["warnings"]
    card["data"]["source"] = "invoice"
    result["from_document"] = {"name": doc["name"], "invoice_number": inv.get("number")}
    return result, summary, card


async def forecast(ctx: ToolContext, args: dict):
    t = today()
    end_of_month = date(t.year + (t.month == 12), t.month % 12 + 1, 1) - timedelta(days=1)
    horizon = args.get("horizon") or ("custom_date" if args.get("until") else "end_of_month")
    if horizon == "next_30_days":
        until = t + timedelta(days=30)
    elif horizon == "custom_date" and args.get("until"):
        try:
            until = date.fromisoformat(args["until"])
        except ValueError:
            raise ToolError(f"Дата {args['until']} не в формате YYYY-MM-DD", "Уточни дату.")
    else:
        until = end_of_month
    if until < t:
        raise ToolError("Дата прогноза в прошлом", "Уточни дату в будущем.")
    days_left = (until - t).days + 1

    acc_res, _, _ = await get_accounts(ctx, {})
    gaps = list(acc_res["gaps"])
    balance = Decimal(str(acc_res["total_known_balance"]))
    history = [flatten(d) for d in await _api(ctx.bank.documents(ctx.cid, docType="PAYDOCBY"), "история платежей", "")]
    done = [h for h in history if h["status_id"] in (17020, 17041) and h["date"] and h["amount"]]
    pending = [h for h in history if h["status_id"] == 17010 and h["amount"]]

    facts, assumptions = [], []
    facts.append(f"Остаток на счетах на {t.isoformat()}: {money(balance)} (GET /accounts/{{iban}}/balance)")

    # A. известные будущие списания: плановые платежи (пока не заведены) + подготовленные, но не отправленные
    planned = [{"amount": float(p["amount"]), "description": p.get("description") or "Платёж", "date": p.get("date")}
               for p in (args.get("extra_payments") or [])]
    known_out = sum(Decimal(str(p["amount"])) for p in planned)
    if planned:
        facts.append("Учтены платежи из вашего вопроса: " + "; ".join(f"{p['description']} — {money(p['amount'])}"
                                                                         for p in planned))
    if pending:
        gaps.append(f"Есть {len(pending)} черновик(а) «Готов к подписанию» на "
                    f"{money(sum(Decimal(str(p['amount'])) for p in pending))} — в прогноз не включены, пока не отправлены")
    tx = taxes.summary(ctx.cid, t, revenue=await _revenue_q(ctx))
    tax_due = [o for o in tx["obligations"] if not o["paid"] and o["due"] <= until.isoformat()]
    tax_known = [o for o in tax_due if o["amount"] is not None]
    if tax_known:
        known_out += sum(Decimal(str(o["amount"])) for o in tax_known)
        facts.append("Налоги со сроком до этой даты (режим: " + tx["regime_label"] + "): " + "; ".join(
            f"{o['title']} — {money(o['amount'])}{' (оценка)' if o['estimate'] else ''} до {o['due']}"
            for o in tax_known))
    for o in tax_due:
        if o["amount"] is None:
            gaps.append(f"{o['title']} (срок {o['due']}): сумма неизвестна — {o['basis']}")
    later = [o for o in tx["obligations"] if not o["paid"] and o["due"] > until.isoformat() and o["amount"]]
    if later:
        facts.append("После этой даты понадобятся ещё: " + "; ".join(
            f"{o['title']} — {money(o['amount'])} до {o['due']}" for o in later))
    if not tx["regime"]:
        gaps.append("Налоговый режим не выбран — налоги в прогноз не включены")
    occ = plans.occurrences(ctx.cid, t, until)
    pay_occ = [o for o in occ if o["kind"] == "payment"]
    inc_occ = [o for o in occ if o["kind"] == "income"]
    if pay_occ:
        known_out += sum(Decimal(str(o["amount"])) for o in pay_occ)
        facts.append("Плановые платежи (заданы вами): " + "; ".join(
            f"{o['title']} — {money(o['amount'])} {o['date']}" for o in pay_occ))
    expected_income = sum(Decimal(str(o["amount"])) for o in inc_occ)
    if inc_occ:
        assumptions.append("Ожидаемые поступления (заданы вами, могут не прийти или задержаться): " + "; ".join(
            f"{o['title']} — {money(o['amount'])} {o['date']}" for o in inc_occ))
    if not plans.list_plans(ctx.cid):
        gaps.append("Плановые платежи и поступления не заданы — скажите, например, «аренда 1500 каждое 5-е число» "
                    "или «жду 8000 от заказчика 28-го», и я учту их")
    window_from = t - timedelta(days=30)
    inc_hist = await _incoming(ctx, window_from.isoformat(), t.isoformat())
    inc_per_day = Decimal(0)
    if inc_hist is None:
        gaps.append("Поступления из банка получить не удалось — прогноз учитывает только расходы"
                    + (" и ожидаемые поступления, которые вы задали" if inc_occ else ""))
    elif inc_hist:
        inc_sum = sum(Decimal(str(r["amount"])) for r in inc_hist)
        inc_per_day = (inc_sum / 30).quantize(Decimal("0.01"))
        facts.append(f"Поступления за 30 дней ({window_from.isoformat()} – {t.isoformat()}): {len(inc_hist)} шт. на "
                     f"{money(inc_sum)} (GET /clients/{{id}}/incoming, расширение банка-заглушки)")
    else:
        gaps.append("Поступлений за последние 30 дней нет")
    scen_a = balance - known_out

    # B. экстраполяция по истории
    hist_dates = sorted(h["date"] for h in done)
    span_days = ((date.fromisoformat(hist_dates[-1]) - date.fromisoformat(hist_dates[0])).days + 1) if done else 0
    outflow = sum(Decimal(str(h["amount"])) for h in done)
    per_day = (outflow / span_days) if span_days else Decimal(0)
    projected = (per_day * days_left).quantize(Decimal("0.01"))
    projected_in = (inc_per_day * days_left).quantize(Decimal("0.01"))
    if projected_in:
        assumptions.append(f"Поступления до {until.isoformat()} будут такими же, как в среднем за 30 дней: "
                           f"{money(inc_per_day)}/день × {days_left} дн. = {money(projected_in)}")
    scen_b = balance - known_out - projected + projected_in
    if done:
        facts.append(f"История исходящих платежей: {len(done)} шт. на {money(outflow)} за {hist_dates[0]} – "
                     f"{hist_dates[-1]} ({span_days} дн.) (GET /clients/{{id}}/documents)")
        assumptions.append(f"Расход до {until.isoformat()} будет таким же, как в среднем за период истории: "
                           f"{money(per_day)}/день × {days_left} дн. = {money(projected)}")
    else:
        gaps.append("Истории платежей нет — экстраполяция невозможна")

    # регулярность: нужно ≥ 3 платежей одному получателю с интервалом ≥ 25 дней — иначе не выдаём за регулярный
    by_cp: dict[str, list] = {}
    for h in done:
        by_cp.setdefault(h["counterparty"] or "?", []).append(h["date"])
    regular = [cp for cp, ds in by_cp.items() if len(ds) >= 3 and
               (date.fromisoformat(max(ds)) - date.fromisoformat(min(ds))).days >= 50]
    if not regular:
        gaps.append(f"Регулярные платежи выявить нельзя: история всего {span_days} дн.; для этого нужно минимум "
                    "2–3 месяца. Повторяющиеся получатели за период: "
                    + (", ".join(f"{cp} ({len(ds)})" for cp, ds in by_cp.items() if len(ds) > 1) or "нет"))

    def verdict(x: Decimal) -> str:
        return "хватит" if x >= 0 else "не хватит"

    res = {
        "today": t.isoformat(), "until": until.isoformat(), "days_left": days_left,
        "balance": float(balance), "known_outflows": float(known_out),
        "scenario_known": {"remaining": float(scen_a), "verdict": verdict(scen_a),
                           "basis": "только известные списания (факт)"},
        "scenario_extrapolated": {"remaining": float(scen_b), "verdict": verdict(scen_b) if done else "нет данных",
                                  "projected_outflow": float(projected), "per_day": float(per_day.quantize(Decimal('0.01'))),
                                  "projected_income": float(projected_in),
                                  "basis": "экстраполяция среднего расхода и поступлений по истории (допущение)"},
        "facts": facts, "assumptions": assumptions, "gaps": gaps, "accounts": acc_res["accounts"],
        "history_by_counterparty": {cp: len(ds) for cp, ds in by_cp.items()},
        "taxes_included": [o["id"] for o in tax_known],
        "planned_included": [f"{o['id']}@{o['date']}" for o in pay_occ],
        "expected_income": float(expected_income),
        "scenario_with_income": ({"remaining": float(scen_a + expected_income),
                                  "verdict": verdict(scen_a + expected_income),
                                  "basis": "известные списания + ожидаемые вами поступления (допущение)"}
                                 if inc_occ else None),
    }
    summary = (f"Остаток {money(balance)}; по известным списаниям {verdict(scen_a)} ({money(scen_a)}), "
               f"по экстраполяции {res['scenario_extrapolated']['verdict']} ({money(scen_b)})"
               + (f"; с ожидаемыми поступлениями {money(scen_a + expected_income)}" if inc_occ else ""))
    return res, summary, {"kind": "forecast", "data": res}


async def search_incoming(ctx: ToolContext, args: dict):
    rows = await _incoming(ctx, args.get("date_from"), args.get("date_to"))
    if rows is None:
        raise ToolError("Банк не отдал поступления (выписку)", "Предложи повторить через минуту.")
    if args.get("payer"):
        rows = [r for r in rows if match_cp(args["payer"], r["payerName"], r["payerUnp"]) >= 0.6]
    items = [{"document_id": r["id"], "date": r["date"], "amount": r["amount"], "counterparty": r["payerName"],
              "counterparty_unp": r["payerUnp"], "counterparty_account": r["payerAccount"], "purpose": r["purpose"],
              "status": "Зачислено", "credit_account": r["creditAccount"], "favorite": False} for r in rows]
    total = round(sum(r["amount"] for r in rows), 2)
    res = {"direction": "in", "count": len(items), "total": total, "items": items[:config.TOOL_RESULT_MAX_ITEMS],
           "data_source": f"GET /api/v1/clients/{ctx.cid}/incoming (расширение банка-заглушки: в API организаторов "
                          "поступлений нет)"}
    if not items:
        res["what_to_offer"] = "Скажи, что поступлений за этот период нет, предложи другой период."
    return res, f"Поступлений: {len(items)} на {money(total)}", {"kind": "payments", "data": res}


async def daily_summary(ctx: ToolContext, _: dict):
    """Утренняя сводка: всё считает код из данных банка и того, что задал пользователь. Модель не нужна."""
    t = today()
    acc, _, _ = await get_accounts(ctx, {})
    history = [flatten(d) for d in await _api(ctx.bank.documents(ctx.cid, docType="PAYDOCBY"), "документы", "")]
    done = sorted([h for h in history if h["status_id"] in (17020, 17041) and h["date"]],
                  key=lambda h: (h["date"], h["document_id"]), reverse=True)
    waiting = [h for h in history if h["status_id"] == 17010 and h["amount"]]
    yesterday = (t - timedelta(days=1)).isoformat()
    fc, _, _ = await forecast(ctx, {"horizon": "end_of_month"})
    tx = taxes.summary(ctx.cid, t, float(acc["total_known_balance"]), await _revenue_q(ctx))
    inc = await _incoming(ctx, (t - timedelta(days=30)).isoformat(), t.isoformat()) or []
    soon_tax = [o for o in tx["obligations"] if not o["paid"] and o["days_left"] <= 30]
    week = plans.occurrences(ctx.cid, t, t + timedelta(days=7))
    items = []

    def add(icon, text, tone="info"):
        items.append({"icon": icon, "text": text, "tone": tone})

    add("💰", f"На счетах {money(acc['total_known_balance'])}" + (f" · {acc['gaps'][0]}" if acc["gaps"] else ""))
    yd = [h for h in done if h["date"] == yesterday]
    if yd:
        add("📤", f"Вчера ушло {len(yd)} платеж(а) на {money(sum(h['amount'] for h in yd))}")
    elif done:
        h = done[0]
        add("📤", f"Последний платёж {h['date']}: {money(h['amount'])} → {h['counterparty']}")
    yin = [r for r in inc if r["date"] == yesterday]
    if yin:
        add("📥", f"Вчера поступило {len(yin)} платеж(а) на {money(sum(r['amount'] for r in yin))}")
    elif inc:
        add("📥", f"Последнее поступление {inc[0]['date']}: {money(inc[0]['amount'])} от {inc[0]['payerName']}")
    if waiting:
        add("✍️", f"Ждут подписи: {len(waiting)} черновик(а) на {money(sum(h['amount'] for h in waiting))}", "warning")
    for o in soon_tax:
        add("🧾", f"{o['title']} — до {o['due']}"
            + (f", {money(o['amount'])}" if o["amount"] is not None else ", сумма не задана"), "warning")
    if not tx["regime"]:
        add("🧾", "Налоговый режим не выбран — напоминаний о налогах нет")
    for o in week:
        add("📅" if o["kind"] == "payment" else "📥",
            f"{o['date']}: {o['title']} — {'−' if o['kind'] == 'payment' else '+'}{money(o['amount'])}")
    sk = fc["scenario_known"]
    sb = fc["scenario_extrapolated"]
    add("📈", f"До конца месяца по известным списаниям {sk['verdict']} ({money(sk['remaining'])}); "
        f"если тратить как раньше — {sb['verdict']} ({money(sb['remaining'])})",
        "danger" if sk["verdict"] == "не хватит" else ("warning" if sb["verdict"] == "не хватит" else "info"))
    res = {"client_id": ctx.cid, "today": t.isoformat(), "client": acc["client"]["name"], "items": items,
           "data_note": "Посчитано кодом по данным банка, налоговому профилю и вашим плановым событиям."}
    return res, "; ".join(i["text"] for i in items), {"kind": "summary", "data": res}


async def add_planned_item(ctx: ToolContext, args: dict):
    try:
        d = date.fromisoformat(args["date"])
        said = _last_user_text(ctx.session)
        if not args.get("monthly") and re.search(r"кажд\w*|ежемесячн\w*|раз в месяц", said, re.IGNORECASE):
            args = {**args, "monthly": True}  # «каждое 28-е» — пользователь сказал «каждое», модель потеряла флаг
        if not (args.get("title") or "").strip():  # «Аренда 1500 каждое 28-е» → название «Аренда»
            m = re.match(r"\s*(?:жду\s+)?([А-Яа-яЁё][А-Яа-яЁё\s\-]{1,40}?)\s+\d", said)
            if m:
                args = {**args, "title": m.group(1).strip().capitalize()}
        if args.get("monthly"):
            # «каждое 28-е»: первая дата — ближайшее 28-е от сегодня (модель часто ставит через месяц)
            d = plans.next_monthly(today(), d.day)
        elif d < today():
            raise ValueError(f"дата {d.isoformat()} уже прошла")
        item = plans.add(ctx.cid, args["kind"], args.get("title") or "", float(args["amount"]), d.isoformat(),
                         bool(args.get("monthly")))
    except (ValueError, KeyError) as e:
        raise ToolError(f"Не удалось сохранить: {e}", "Уточни сумму и дату (YYYY-MM-DD).")
    res, _, card = await list_planned_items(ctx, {})
    res["added"] = item
    what = "Плановый платёж" if item["kind"] == "payment" else "Ожидаемое поступление"
    res["first_date_note"] = f"Ближайшая дата — {item['date']} (рассчитал код). Называй пользователю именно её."
    return res, (f"{what} сохранён(о): {item['title']} — {money(item['amount'])} "
                 f"{'каждый месяц, ближайшая дата ' if item['monthly'] else ''}{item['date']}"), card


async def remove_planned_item(ctx: ToolContext, args: dict):
    if not plans.remove(ctx.cid, args["id"]):
        raise ToolError(f"Нет запланированного с id {args['id']}", "Покажи список через list_planned_items.")
    res, summ, card = await list_planned_items(ctx, {})
    return res, "Удалено. " + summ, card


async def list_planned_items(ctx: ToolContext, _: dict):
    items = plans.list_plans(ctx.cid)
    t = today()
    nxt = plans.occurrences(ctx.cid, t, t + timedelta(days=31))
    res = {"client_id": ctx.cid, "items": items, "next_30_days": nxt,
           "note": "Задано пользователем. Плановые платежи агент не отправляет сам — только учитывает в прогнозе."}
    return res, f"Запланировано: {len(items)}; в ближайшие 30 дней событий: {len(nxt)}", {"kind": "plans", "data": res}


async def get_taxes(ctx: ToolContext, _: dict):
    acc, _, _ = await get_accounts(ctx, {})
    s = taxes.summary(ctx.cid, today(), float(acc["total_known_balance"]), await _revenue_q(ctx))
    if not s["regime"]:
        s["next_step"] = ("Режим не выбран: спроси через ask_user — общая система (подоходный налог) или единый налог; "
                          "если не знает — по умолчанию ИП на общей системе.")
    elif s["unknown_amounts"]:
        s["next_step"] = "Для точной суммы спроси: " + "; ".join(s["unknown_amounts"])
    summ = (f"Режим: {s['regime_label']}; обязательств: {len(s['obligations'])}; резерв {money(s['reserve'])}"
            if s["regime"] else "Налоговый режим не выбран")
    return s, summ, {"kind": "taxes", "data": s}


async def set_tax_profile(ctx: ToolContext, args: dict):
    cur = taxes.get_profile(ctx.cid) or {}
    reg = args.get("regime") or cur.get("regime")
    if not reg:
        raise ToolError("Не указан налоговый режим", "Спроси: общая система или единый налог.")
    for k in ("single_monthly", "quarter_income"):
        if args.get(k) is not None and not 0 < float(args[k]) < 100_000_000:
            raise ToolError(f"Некорректное значение {k}: {args[k]}", "Уточни сумму.")
    if cur.get("regime") and reg != cur["regime"] and not cur.get("assumed"):
        # смену режима подтверждает человек кнопкой (как платёж), модель не может «согласиться» за него
        data = {"client_id": ctx.cid, "from_regime": cur["regime"], "to_regime": reg,
                "from_label": taxes.REGIMES[cur["regime"]], "to_label": taxes.REGIMES[reg],
                "single_monthly": args.get("single_monthly"), "quarter_income": args.get("quarter_income")}
        res = {**data, "saved": False,
               "next_step": "Перескажи пользователю: «Режим пока не изменён — чтобы сменить, нажмите «Сменить режим» "
                            "в карточке выше»."}
        return res, f"Смена режима ждёт подтверждения: {data['from_label']} → {data['to_label']}", \
            {"kind": "tax_change", "data": data}
    changes = {"regime": reg, "assumed": False}
    for k in ("single_monthly", "quarter_income"):
        if args.get(k) is not None:
            changes[k] = float(args[k])
    taxes.save_profile(ctx.cid, **changes)
    res, summ, card = await get_taxes(ctx, {})
    return res, "Сохранено. " + summ, card


def _user_provided(value: str, session, with_document: bool = True) -> bool:
    """Значение есть в словах пользователя (и, если with_document, в загруженном им документе), а не придумано
    моделью. Текст документа приклеивается к сообщению после маркера — для with_document=False он отрезается."""
    v = re.sub(r"\s", "", value or "").upper()
    if not v:
        return False
    texts = [b.get("text", "").split("[ЗАГРУЖЕН ДОКУМЕНТ")[0]
             for m in session.messages if m["role"] == "user" and isinstance(m["content"], list)
             for b in m["content"] if isinstance(b, dict) and b.get("type") == "text"]
    if with_document and session.last_document:
        texts.append(session.last_document.get("text") or "")
    return any(v in re.sub(r"\s", "", t).upper() for t in texts)


async def pay_tax(ctx: ToolContext, args: dict):
    """Платёж налога — обычное платёжное поручение в бюджет. Сумму берёт код из налогового модуля, реквизиты
    получателя — только из слов пользователя или его документа (извещение налоговой, личный кабинет)."""
    t = today()
    prefix = {"fszn": "fszn-", "income": "osn-income-", "single": "single-"}.get(args.get("tax") or "")
    obls = taxes.obligations(taxes.get_profile(ctx.cid), t, await _revenue_q(ctx))
    ob = next((o for o in obls if prefix and o["id"].startswith(prefix) and not o["paid"]), None)
    if not ob:
        raise ToolError("Не нашёл такой неуплаченный налог",
                        "Проверь налоговый режим через get_taxes: " + (", ".join(o["id"] for o in obls) or "режим не выбран"))
    missing = [k for k, label in (("recipient_name", "получатель"), ("recipient_unp", "УНП получателя"),
                                  ("recipient_account", "счёт получателя")) if not (args.get(k) or "").strip()]
    if missing or not _user_provided(args.get("recipient_account"), ctx.session):
        raise ToolError("Реквизиты получателя налога я не подставляю сам: нужны получатель, УНП и счёт из извещения "
                        "налоговой или личного кабинета плательщика.",
                        "Попроси пользователя назвать реквизиты из извещения (или загрузить его PDF) — ничего не "
                        "придумывай и не бери из других платежей.")
    amount = args.get("amount") or ob["amount"]
    if not amount:
        raise ToolError(f"Сумма налога «{ob['title']}» неизвестна", "Спроси сумму у пользователя.")
    code = (args.get("budget_code") or "").strip()
    purpose = f"{ob['title']}" + (f". Код платежа в бюджет {code}" if code else "")
    result, summary, card = await prepare_payment(ctx, {
        "counterparty_name": args["recipient_name"], "counterparty_unp": args["recipient_unp"],
        "counterparty_account": args["recipient_account"], "bank_bic": args.get("bank_bic"),
        "amount": amount, "purpose": purpose, "_tax_obligation_id": ob["id"]})
    extra = [{"code": "TAX_PAYMENT", "severity": "info",
              "message": f"Платёж налога: {ob['title']}, срок {ob['due']}. После подписи налог отметится уплаченным."}]
    if code:
        extra.append({"code": "BUDGET_CODE_IN_PURPOSE", "severity": "info",
                      "message": "Код платежа в бюджет указан в назначении: в API банка нет отдельного поля для "
                                 "бюджетных платежей."})
    else:
        extra.append({"code": "NO_BUDGET_CODE", "severity": "warning",
                      "message": "Не указан код платежа в бюджет — без него банк может не принять платёж. Возьмите "
                                 "код из извещения налоговой."})
    if ob["estimate"] and not args.get("amount"):
        extra.append({"code": "TAX_AMOUNT_ESTIMATE", "severity": "warning",
                      "message": f"Сумма — оценка ({ob['basis']}). Сверьте с извещением или декларацией."})
    result["warnings"] = extra + result.get("warnings", [])
    if card:
        card["data"]["warnings"] = result["warnings"]
    if result.get("can_confirm"):
        ctx.session.tax_drafts[result["document_id"]] = ob["id"]
    result["tax"] = {"id": ob["id"], "title": ob["title"], "due": ob["due"]}
    return result, summary, card


async def mark_tax_paid(ctx: ToolContext, args: dict):
    obls = taxes.obligations(taxes.get_profile(ctx.cid), today())
    known = [o["id"] for o in obls]
    prefix = {"fszn": "fszn-", "income": "osn-income-", "single": "single-"}.get(args.get("tax") or "")
    oid = args.get("obligation_id") or next((o["id"] for o in obls if prefix and o["id"].startswith(prefix)
                                              and not o["paid"]), None)
    if oid not in known:
        raise ToolError(f"Не нашёл такой неуплаченный налог ({args.get('tax') or oid})",
                        f"Доступные: {', '.join(known) or 'нет — режим не выбран'}.")
    taxes.mark_paid(ctx.cid, oid)
    res, summ, card = await get_taxes(ctx, {})
    return res, f"{oid} отмечен уплаченным. " + summ, card


def _last_user_text(session) -> str:
    """Текст последнего сообщения пользователя (без служебных пометок кода в квадратных скобках)."""
    for m in reversed(session.messages):
        if m["role"] != "user" or not isinstance(m["content"], list):
            continue
        texts = [b.get("text", "") for b in m["content"] if isinstance(b, dict) and b.get("type") == "text"]
        if texts:
            return re.sub(r"^\[[^\]]*\]\s*", "", texts[-1])
    return ""


async def compare_salary_programs(ctx: ToolContext, args: dict):
    # маленькая модель иногда теряет ставку из вопроса: «банк предлагает 0,5%» — это слова пользователя, берём их кодом
    if args.get("offered_rate_percent") is None:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*%", _last_user_text(ctx.session))
        if m:
            args = {**args, "offered_rate_percent": float(m.group(1).replace(",", "."))}
    try:
        r = salary.compare(float(args["payroll_month"]), employees=args.get("employees"),
                           offered_rate=args.get("offered_rate_percent"),
                           current_rko_fee=float(args.get("current_rko_fee") or 0),
                           cash_other_atm=args.get("cash_other_atm_month"), young=bool(args.get("young_employees")))
    except ValueError as e:
        raise ToolError(str(e), "Уточни у пользователя фонд зарплаты в месяц или ставку банка.")
    if r["best"] is None:
        r["next_step"] = "Скажи, что точный ответ зависит от ставки банка, и назови ставку безубыточности."
    return r, r["verdict"], {"kind": "salary", "data": r}


async def get_audit_trail(ctx: ToolContext, args: dict):
    sid = current_session.get()
    events = audit.session(sid)
    if args.get("scope", "last_request") == "last_request":
        turns = [e["turn_id"] for e in events if e["event"] == "turn_started" and e["turn_id"] != current_turn.get()]
        last = turns[-1] if turns else None
        events = [e for e in events if e["turn_id"] in (last, current_turn.get())]
    keep = {"api_call", "tool_call", "tool_result", "draft_prepared", "confirmation_requested", "confirmation_given",
            "confirmation_declined", "otp_issued", "otp_failed", "payment_signed", "payment_sign_failed",
            "clarification_asked", "error"}
    compact = []
    for e in events:
        if e["event"] not in keep or (e["event"] in ("tool_call", "tool_result") and e.get("tool") == "get_audit_trail"):
            continue
        c = {k: v for k, v in e.items() if k not in ("session_id", "client_id", "event_id", "body")}
        if e["event"] == "error" and e.get("where") == "grounding":
            # не отдаём модели её же выдуманные числа — иначе они станут «известными» фактами
            c["message"] = "ответ модели отклонён: в нём были цифры, которых нет в данных банка"
        compact.append(c)
    return {"events": compact[-60:], "count": len(compact)}, f"{len(compact)} записей журнала", None


IMPL = {"get_accounts": get_accounts, "find_counterparty": find_counterparty, "search_payments": search_payments,
        "prepare_payment": prepare_payment, "repeat_last_payment": repeat_last_payment, "pay_document": pay_document, "forecast": forecast, "get_audit_trail": get_audit_trail,
        "get_taxes": get_taxes, "set_tax_profile": set_tax_profile, "mark_tax_paid": mark_tax_paid,
        "compare_salary_programs": compare_salary_programs, "add_planned_item": add_planned_item,
        "list_planned_items": list_planned_items, "remove_planned_item": remove_planned_item,
        "daily_summary": daily_summary, "search_incoming": search_incoming, "pay_tax": pay_tax}


async def run_tool(bank: BankClient, session, name: str, args: dict):
    if name not in IMPL:
        raise ToolError(f"Неизвестный инструмент {name}")
    sid, tid = current_session.get(), current_turn.get()
    before = len(audit.session(sid, tid))
    # служебные параметры (с «_») ставит только код; от модели их не принимаем
    args = {k: v for k, v in (args or {}).items() if not str(k).startswith("_")}
    result, summary, card = await IMPL[name](ToolContext(bank, session), args)
    calls = [e for e in audit.session(sid, tid)[before:] if e["event"] == "api_call"]
    if isinstance(result, dict) and calls and name != "get_audit_trail":
        result["sources"] = [{"endpoint": f"{e['method']} {e['path']}", "params": e.get("params") or None,
                              "http_status": e["status"], "request_id": e["request_id"]} for e in calls]
        # время получения данных: банк отдаёт состояние «на сейчас», пользователь видит, на какой момент
        result["data_as_of"] = datetime.now().strftime("%H:%M:%S")
    if card and calls:
        card["data"]["sources"] = result["sources"]
        card["data"]["data_as_of"] = result["data_as_of"]
    return result, summary, card


def to_tool_content(result: Any) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)
