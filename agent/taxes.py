"""Налоги ИП (РБ, 2026): профиль режима, календарь обязательств, резерв под неуплаченные налоги.

Всё считает код по таблице RULES (ставки, сроки, источник, проверено ли). Модель только спрашивает и вызывает
инструменты. Это напоминание о сроках, а не налоговая консультация.

Ограничения (честно показываются пользователю):
- поступлений в API нет → подоходный налог на ОСН — оценка только по доходу, который назвал пользователь;
- налоговых платежей в истории нет → «уплачено» отмечает пользователь (mark_tax_paid);
- срок с выходного/праздника переносится на рабочий день; Радуница и переносы по Совмину не учтены.
"""
import json
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = Path(os.getenv("TAX_STORE") or ROOT / "data" / "tax_profiles.json")
DISCLAIMER = "Напоминание о сроках по общим правилам 2026 года, не налоговая консультация. Суммы-оценки сверьте с бухгалтером."

MZP_2026 = 858.0
RULES = {
    "osn_rate": {"value": 0.20, "source": "НК РБ ст. 214 (nalog.gov.by)", "verified": True},
    "osn_norm": {"value": 0.20, "source": "норматив расходов 20% (для части видов деятельности с 2026 — 30%)",
                 "verified": True},
    "osn_due": {"value": "22-е число месяца после квартала / полугодия / 9 мес. / года", "source": "НК РБ ст. 217",
                "verified": True},
    "fszn": {"value": 0.35, "source": "35% (29% пенсионные + 6% соцстрах); база не больше 12 МЗП за год; "
                                      "МЗП 2026 = 858 BYN; срок — до 31 марта следующего года (Закон от 18.08.2025)",
             "verified": True},
    "single_due": {"value": "не позднее 1-го числа месяца", "source": "НК РБ ст. 342 — общее правило не сверено, "
                                                                     "подтверждено только для января 2026",
                   "verified": False},
    "single_surcharge": {"value": 0.06, "source": "доплата 6% с превышения выручки над 40× единого налога за квартал",
                         "verified": True},
}
REGIMES = {"osn": "Общая система (подоходный налог)", "single": "Единый налог"}
RESERVE_DAYS = 45  # сроки в ближайшие 45 дней резервируем всегда, даже если период ещё не начался

_lock = threading.Lock()


# ----------------------------------------------------------------------------- профиль
def _load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def get_profile(client_id: int) -> dict | None:
    return _load().get(str(client_id))


def save_profile(client_id: int, **changes) -> dict:
    with _lock:
        data = _load()
        p = data.get(str(client_id)) or {"regime": None, "assumed": False, "single_monthly": None,
                                         "quarter_income": None, "paid": []}
        p.update({k: v for k, v in changes.items() if v is not None or k in ("single_monthly", "quarter_income")})
        p["updated"] = datetime.now().isoformat(timespec="seconds")
        data[str(client_id)] = p
        STORE.parent.mkdir(parents=True, exist_ok=True)
        STORE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return p


def mark_paid(client_id: int, obligation_id: str) -> dict:
    p = get_profile(client_id) or {}
    return save_profile(client_id, paid=sorted(set(p.get("paid") or []) | {obligation_id}))


def reset():
    with _lock:
        STORE.unlink(missing_ok=True)


# ----------------------------------------------------------------------------- календарь
HOLIDAYS = {(1, 1), (1, 2), (1, 7), (3, 8), (5, 1), (5, 9), (7, 3), (11, 7), (12, 25)}  # государственные праздники РБ


def workday(d: date) -> date:
    """Срок в выходной или праздник переносится на следующий рабочий день (Радуница и переносы рабочих дней
    по постановлению Совмина не учитываются)."""
    while d.weekday() >= 5 or (d.month, d.day) in HOLIDAYS:
        d += timedelta(days=1)
    return d


def _osn_next(today: date) -> tuple[str, str, date]:
    """Ближайший срок подоходного налога на ОСН: (id, период, срок)."""
    y = today.year
    for pid, label, due in [(f"{y - 1}-Y", f"{y - 1} год", date(y, 1, 22)), (f"{y}-Q1", f"I квартал {y}", date(y, 4, 22)),
                            (f"{y}-H1", f"полугодие {y}", date(y, 7, 22)), (f"{y}-9M", f"9 месяцев {y}", date(y, 10, 22)),
                            (f"{y}-Y", f"{y} год", date(y + 1, 1, 22))]:
        if workday(due) >= today:
            return pid, label, workday(due)
    raise AssertionError


def _money(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",") + " BYN"


def obligations(profile: dict | None, today: date, revenue: dict | None = None) -> list[dict]:
    """revenue — фактическая выручка с начала квартала по поступлениям банка: {amount, since}.
    Используется, если пользователь не назвал доход за квартал сам."""
    if not profile or not profile.get("regime"):
        return []
    paid = set(profile.get("paid") or [])
    out = []

    def add(oid, title, due, amount, estimate, basis, source, verified=True, accrued=True):
        out.append({"id": oid, "title": title, "due": due.isoformat(), "days_left": (due - today).days,
                    "amount": round(amount, 2) if amount is not None else None, "estimate": estimate,
                    "basis": basis, "source": source, "verified": verified, "accrued": accrued,
                    "paid": oid in paid})

    # взносы за год платятся до 31 марта следующего: до этой даты ближайшие — за прошлый год
    fszn_year = today.year if today > workday(date(today.year, 3, 31)) else today.year - 1
    fszn_amount = RULES["fszn"]["value"] * MZP_2026 * 12
    if profile["regime"] == "osn":
        pid, label, due = _osn_next(today)
        q = profile.get("quarter_income")
        k = (1 - RULES["osn_norm"]["value"]) * RULES["osn_rate"]["value"]
        if q:
            amount, basis = q * k, (f"оценка доплаты за последний квартал: 20% × (доход за квартал {_money(q)} − "
                                    "20% норматив расходов)")
        elif revenue and revenue.get("amount"):
            amount = revenue["amount"] * k
            basis = (f"оценка по фактическим поступлениям с {date.fromisoformat(revenue['since']):%d.%m.%Y} по сегодня "
                     f"({_money(revenue['amount'])}): 20% × (выручка − 20% норматив расходов); квартал ещё не закончился")
        else:
            amount, basis = None, "сумма зависит от дохода — назовите доход за квартал"
        add(f"osn-income-{pid}", f"Подоходный налог за {label}", due, amount, True, basis,
            RULES["osn_rate"]["source"] + "; " + RULES["osn_due"]["source"])
        add(f"fszn-{fszn_year}", f"Взносы в ФСЗН за {fszn_year} год", workday(date(fszn_year + 1, 3, 31)),
            fszn_amount, True, "35% × 12 МЗП (858 BYN) — потолок; если доход за год меньше 10 296 BYN, взнос меньше",
            RULES["fszn"]["source"])
    else:
        m = profile.get("single_monthly")
        d = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
        while (d - today).days <= 62:
            add(f"single-{d:%Y-%m}", f"Единый налог за {d:%m.%Y}", workday(d), m, False,
                "фиксированная ставка, которую вы указали" if m else "укажите вашу ставку единого налога в месяц",
                RULES["single_due"]["source"], verified=False, accrued=(d - today).days <= RESERVE_DAYS)
            d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        add(f"fszn-{fszn_year}", f"Взносы в ФСЗН за {fszn_year} год", workday(date(fszn_year + 1, 3, 31)),
            fszn_amount, True, "не меньше 35% МЗП за каждый месяц уплаты единого налога: 300,30 × 12 мес.",
            RULES["fszn"]["source"])
    return sorted(out, key=lambda o: o["due"])


def reserve(obls: list[dict]) -> tuple[float, list[dict]]:
    """Сколько держать на счетах: неуплаченные налоги с известной суммой, начисленные за текущий период
    или со сроком в ближайшие RESERVE_DAYS дней."""
    items = [o for o in obls if not o["paid"] and o["amount"] is not None
             and (o["accrued"] or o["days_left"] <= RESERVE_DAYS)]
    return round(sum(o["amount"] for o in items), 2), items


def summary(client_id: int, today: date, total_balance: float | None = None, revenue: dict | None = None) -> dict:
    p = get_profile(client_id)
    obls = obligations(p, today, revenue)
    res, items = reserve(obls)
    unknown = [o for o in obls if not o["paid"] and o["amount"] is None]
    out = {"client_id": client_id, "profile": p, "regime": (p or {}).get("regime"),
           "regime_label": REGIMES.get((p or {}).get("regime"), "не выбран"),
           "assumed": bool((p or {}).get("assumed")), "today": today.isoformat(), "obligations": obls,
           "reserve": res, "reserve_items": [o["id"] for o in items],
           "unknown_amounts": [o["title"] for o in unknown], "disclaimer": DISCLAIMER}
    if total_balance is not None:
        out["total_balance"] = round(total_balance, 2)
        out["free_after_reserve"] = round(total_balance - res, 2)
    if p and p.get("regime") == "single":
        out["not_covered"] = ["доплата 6% при превышении выручки над 40× единого налога за квартал"]
    return out


def reserve_warning(client_id: int, today: date, total_after: float, revenue: dict | None = None,
                    exclude: str | None = None) -> dict | None:
    """Предупреждение для prepare_payment: после платежа на всех счетах меньше, чем нужно на налоги.
    exclude — налог, который этим платежом и оплачивается (его резерв не нужен)."""
    res, items = reserve([o for o in obligations(get_profile(client_id), today, revenue) if o["id"] != exclude])
    if not items or total_after >= res:
        return None
    lst = "; ".join(f"{o['title']} — {_money(o['amount'])} до {date.fromisoformat(o['due']):%d.%m.%Y}" for o in items)
    return {"code": "TAX_RESERVE", "severity": "danger",
            "message": f"После платежа на счетах останется {_money(total_after)}, а на неуплаченные налоги нужно "
                       f"{_money(res)}: {lst}. Не хватит {_money(res - total_after)}."}
