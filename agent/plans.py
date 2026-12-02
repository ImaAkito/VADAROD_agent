"""Плановые платежи и ожидаемые поступления, которые задал сам пользователь («аренда 1500 каждое 5-е число»,
«жду 8000 от заказчика 28-го»).

Зачем: в банковском API нет ни плановых платежей, ни поступлений, а по 2 неделям истории регулярность честно не
определить. Поэтому регулярное задаёт человек, а не «догадка» по истории. Прогноз учитывает плановые платежи как
известные списания, а ожидаемые поступления — отдельно, как допущение (деньги могут не прийти).
"""
import json
import os
import threading
import uuid
from calendar import monthrange
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = Path(os.getenv("PLANS_STORE") or ROOT / "data" / "plans.json")
_lock = threading.Lock()
KINDS = {"payment": "плановый платёж", "income": "ожидаемое поступление"}


def _load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _save(data: dict):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def list_plans(client_id: int) -> list[dict]:
    return _load().get(str(client_id), [])


def add(client_id: int, kind: str, title: str, amount: float, first_date: str, monthly: bool) -> dict:
    if kind not in KINDS:
        raise ValueError("kind: payment | income")
    if not 0 < amount < 100_000_000:
        raise ValueError(f"Сумма {amount} вне допустимого диапазона")
    d = date.fromisoformat(first_date)
    item = {"id": uuid.uuid4().hex[:6], "kind": kind, "title": title.strip()[:80] or KINDS[kind], "amount": round(amount, 2),
            "date": d.isoformat(), "monthly": bool(monthly), "created": datetime.now().isoformat(timespec="seconds")}
    with _lock:
        data = _load()
        data.setdefault(str(client_id), []).append(item)
        _save(data)
    return item


def remove(client_id: int, plan_id: str) -> bool:
    with _lock:
        data = _load()
        items = data.get(str(client_id), [])
        keep = [p for p in items if p["id"] != plan_id]
        data[str(client_id)] = keep
        _save(data)
        return len(keep) != len(items)


def reset():
    with _lock:
        STORE.unlink(missing_ok=True)


def _shift_month(d: date, n: int, day: int) -> date:
    y, m = d.year + (d.month - 1 + n) // 12, (d.month - 1 + n) % 12 + 1
    return date(y, m, min(day, monthrange(y, m)[1]))


def next_monthly(today: date, day: int) -> date:
    """Ближайшая дата ≥ today с этим числом месяца (31 → последний день короткого месяца)."""
    d = _shift_month(today, 0, day)
    return d if d >= today else _shift_month(today, 1, day)


def occurrences(client_id: int, start: date, until: date) -> list[dict]:
    """Все плановые события в [start, until]: ежемесячные разворачиваются по датам (31-е → последний день месяца)."""
    out = []
    for p in list_plans(client_id):
        first = date.fromisoformat(p["date"])
        dates = [first] if not p["monthly"] else []
        if p["monthly"]:
            n = 0
            while (d := _shift_month(first, n, first.day)) <= until:
                dates.append(d)
                n += 1
        for d in dates:
            if start <= d <= until:
                out.append({**{k: p[k] for k in ("id", "kind", "title", "amount", "monthly")}, "date": d.isoformat()})
    return sorted(out, key=lambda o: o["date"])
