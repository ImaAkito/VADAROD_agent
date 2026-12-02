"""Налоги ИП: календарь, резерв, предупреждение в черновике, налоги в прогнозе, напоминание в чате."""
import asyncio
from datetime import date

import httpx
import pytest

import bank.main as bm
from agent import taxes
from agent.audit import audit
from agent.bank_client import BankClient
from agent.llm import MockLLM
from agent.loop import Session, run_turn
from agent.tools import ToolContext, forecast, set_tax_profile

TODAY = date(2026, 11, 24)
CID = 2000000020


@pytest.fixture(autouse=True)
def _iso():
    bm.bank.reset()
    audit.write_file = False
    audit.clear()


@pytest.fixture
def bank():
    return BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))


def turn(session, bank, text):
    async def go():
        return [ev async for ev in run_turn(session, MockLLM(), bank, "sys", text)]
    return asyncio.run(go())


def test_due_dates_move_off_weekends_and_holidays():
    assert taxes.workday(date(2027, 1, 1)) == date(2027, 1, 4)    # праздник + выходные
    assert taxes.workday(date(2026, 12, 1)) == date(2026, 12, 1)  # вторник


def test_osn_obligations():
    taxes.save_profile(1, regime="osn")
    obls = taxes.obligations(taxes.get_profile(1), TODAY)
    inc = obls[0]
    assert (inc["id"], inc["due"], inc["amount"]) == ("osn-income-2026-Y", "2027-01-22", None)  # дохода нет — не выдумываем
    assert obls[1]["id"] == "fszn-2026" and obls[1]["amount"] == 3603.6 and obls[1]["due"] == "2027-03-31"
    taxes.save_profile(1, quarter_income=30000)
    assert taxes.obligations(taxes.get_profile(1), TODAY)[0]["amount"] == 4800.0  # 20% × (30000 − 20%)
    taxes.mark_paid(1, "fszn-2026")
    res, items = taxes.reserve(taxes.obligations(taxes.get_profile(1), TODAY))
    assert res == 4800.0 and [o["id"] for o in items] == ["osn-income-2026-Y"]


def test_single_tax_obligations_marked_unverified():
    taxes.save_profile(1, regime="single", single_monthly=200)
    obls = taxes.obligations(taxes.get_profile(1), TODAY)
    single = [o for o in obls if o["id"].startswith("single-")]
    assert single[0]["due"] == "2026-12-01" and single[0]["amount"] == 200 and single[0]["verified"] is False
    assert single[1]["due"] == "2027-01-04"


def test_reserve_warning_in_draft_does_not_block(bank):
    taxes.save_profile(CID, regime="osn", quarter_income=260000)  # 41 600 + 3 603,60 > остаток 44 780
    evs = turn(Session("r"), bank, "Повтори последний платёж Альфе")
    d = next(e for e in evs if e["type"] == "card" and e["kind"] == "payment_draft")["data"]
    w = next(x for x in d["warnings"] if x["code"] == "TAX_RESERVE")
    assert w["severity"] == "danger" and d["can_confirm"] is True


def test_no_reserve_warning_without_profile(bank):
    evs = turn(Session("r0"), bank, "Повтори последний платёж Альфе")
    d = next(e for e in evs if e["type"] == "card" and e["kind"] == "payment_draft")["data"]
    assert "TAX_RESERVE" not in {w["code"] for w in d["warnings"]}


def test_forecast_includes_taxes(bank):
    taxes.save_profile(CID, regime="single", single_monthly=200)
    s = Session("fc")
    res, _, _ = asyncio.run(forecast(ToolContext(bank, s), {"horizon": "next_30_days"}))
    assert res["taxes_included"] == ["single-2026-12"]
    assert res["known_outflows"] == 200.0
    assert any("ФСЗН" in f for f in res["facts"])  # после горизонта — отдельной строкой


def test_regime_change_requires_confirmation(bank):
    s = Session("ch")
    ctx = ToolContext(bank, s)
    asyncio.run(set_tax_profile(ctx, {"regime": "osn"}))
    res, _, card = asyncio.run(set_tax_profile(ctx, {"regime": "single", "confirmed": True}))  # модель «соглашается» сама
    assert res["saved"] is False and card["kind"] == "tax_change"
    assert taxes.get_profile(CID)["regime"] == "osn"  # без кнопки человека режим не меняется


def test_guard_accepts_deficit_without_minus():
    from agent.guards import collect_numbers, ungrounded
    known = set()
    collect_numbers({"remaining": -118644.96}, known)
    assert ungrounded("По экстраполяции не хватит 118 644,96 BYN", known, False) is None


def test_onboarding_then_reminder_once_per_session(bank):
    s = Session("ob")
    kinds = [e["kind"] for e in turn(s, bank, "Покажи баланс") if e["type"] == "card"]
    assert kinds[0] == "tax_onboarding"
    assert "tax_onboarding" not in [e.get("kind") for e in turn(s, bank, "Покажи баланс")]
    taxes.save_profile(CID, regime="osn")  # режим выбран — карточки выбора нет, сроки налогов в утренней сводке
    evs = turn(Session("ob2"), bank, "Покажи баланс")
    assert "tax_onboarding" not in [e.get("kind") for e in evs]


def test_mark_paid_by_kind(bank):
    from agent.tools import mark_tax_paid
    taxes.save_profile(CID, regime="osn")
    res, _, _ = asyncio.run(mark_tax_paid(ToolContext(bank, Session("mp")), {"tax": "fszn"}))
    assert next(o for o in res["obligations"] if o["id"] == "fszn-2026")["paid"] is True
