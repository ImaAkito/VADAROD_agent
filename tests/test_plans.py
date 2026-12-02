"""Плановые платежи, ожидаемые поступления и утренняя сводка."""
import asyncio
from datetime import date

import httpx
import pytest

import bank.main as bm
from agent import plans, taxes
from agent.audit import audit
from agent.bank_client import BankClient
from agent.loop import Session
from agent.tools import (ToolContext, ToolError, add_planned_item, daily_summary, forecast, remove_planned_item)

CID = 2000000020


@pytest.fixture(autouse=True)
def _iso():
    bm.bank.reset()
    audit.write_file = False


@pytest.fixture
def ctx():
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))
    return ToolContext(bank, Session("pl"))


def test_monthly_occurrences_clamp_to_month_end():
    plans.add(1, "payment", "Связь", 50, "2026-10-31", True)
    ds = [o["date"] for o in plans.occurrences(1, date(2026, 11, 1), date(2027, 2, 28))]
    assert ds == ["2026-11-30", "2026-12-31", "2027-01-31", "2027-02-28"]


def test_forecast_counts_plans_and_income_separately(ctx):
    asyncio.run(add_planned_item(ctx, {"kind": "payment", "title": "Аренда", "amount": 1500, "date": "2026-11-28"}))
    asyncio.run(add_planned_item(ctx, {"kind": "income", "title": "Заказчик", "amount": 8000, "date": "2026-11-29"}))
    res, summary, _ = asyncio.run(forecast(ctx, {"horizon": "end_of_month"}))
    assert res["known_outflows"] == 1500.0 and res["scenario_known"]["remaining"] == 43280.0
    assert res["scenario_with_income"]["remaining"] == 51280.0      # поступление — отдельно, как допущение
    assert any("Заказчик" in a for a in res["assumptions"])


def test_add_validates_and_remove(ctx):
    with pytest.raises(ToolError):
        asyncio.run(add_planned_item(ctx, {"kind": "payment", "amount": -5, "date": "2026-12-01"}))
    res, _, _ = asyncio.run(add_planned_item(ctx, {"kind": "payment", "amount": 100, "date": "2026-12-01"}))
    asyncio.run(remove_planned_item(ctx, {"id": res["added"]["id"]}))
    assert plans.list_plans(CID) == []


def test_daily_summary(ctx):
    taxes.save_profile(CID, regime="single", single_monthly=200)
    asyncio.run(add_planned_item(ctx, {"kind": "payment", "title": "Аренда", "amount": 1500, "date": "2026-11-28"}))
    res, _, card = asyncio.run(daily_summary(ctx, {}))
    text = " ".join(i["text"] for i in res["items"])
    assert card["kind"] == "summary"
    assert "44 780" in text and "Единый налог" in text and "Аренда" in text and "До конца месяца" in text


def test_monthly_starts_from_nearest_day(ctx):
    res, _, _ = asyncio.run(add_planned_item(ctx, {"kind": "payment", "title": "Аренда", "amount": 1500,
                                                   "date": "2026-12-28", "monthly": True}))
    assert res["added"]["date"] == "2026-11-28"  # сегодня 24.11 → ближайшее 28-е
    with pytest.raises(ToolError):
        asyncio.run(add_planned_item(ctx, {"kind": "income", "amount": 100, "date": "2026-11-01"}))


def test_payment_effect_links_balance_taxes_and_plans(ctx):
    from agent.tools import repeat_last_payment
    taxes.save_profile(CID, regime="single", single_monthly=200)
    plans.add(CID, "payment", "Аренда", 1500, "2026-11-28", True)
    plans.add(CID, "income", "Заказчик", 8000, "2026-11-29", False)
    ctx.session.messages.append({"role": "user", "content": [{"type": "text", "text": "Повтори последний платёж Гамме"}]})
    res, _, card = asyncio.run(repeat_last_payment(ctx, {"counterparty": "Гамме"}))
    e = res["effect"]
    assert e["total_after"] == 44780 - res["amount"] and e["reserve_ok"]
    assert [(x["date"], x["kind"]) for x in e["timeline"]] == [("2026-11-28", "plan"), ("2026-12-01", "tax")]
    assert e["end_after"] == round(e["total_after"] - 1500 - 200, 2)           # поступление не входит
    assert e["expected_income"]["end_with_income"] == round(e["end_after"] + 8000, 2)
    assert card["data"]["effect"] == e and "хватает" in e["summary"]


def test_payment_effect_shows_gap(ctx):
    from agent.tools import repeat_last_payment
    plans.add(CID, "payment", "Закупка", 43000, "2026-11-27", False)
    ctx.session.messages.append({"role": "user", "content": [{"type": "text", "text": "Повтори последний платёж Гамме"}]})
    res, _, _ = asyncio.run(repeat_last_payment(ctx, {"counterparty": "Гамме"}))
    assert res["effect"]["first_gap"] == "2026-11-27" and res["effect"]["timeline"][0]["gap"]


def test_every_word_makes_plan_monthly(ctx):
    ctx.session.messages.append({"role": "user", "content": [{"type": "text", "text": "Аренда 1500 каждое 28-е число"}]})
    res, _, _ = asyncio.run(add_planned_item(ctx, {"kind": "payment", "title": "Аренда", "amount": 1500,
                                                   "date": "2026-12-28"}))
    assert res["added"]["monthly"] is True and res["added"]["date"] == "2026-11-28"


def test_title_from_user_words(ctx):
    ctx.session.messages.append({"role": "user", "content": [{"type": "text", "text": "Аренда 1500 каждое 28-е число"}]})
    res, _, _ = asyncio.run(add_planned_item(ctx, {"kind": "payment", "amount": 1500, "date": "2026-11-28"}))
    assert res["added"]["title"] == "Аренда"
