"""Поступления (mock-ext) и оплата налога через агента."""
import asyncio

import httpx
import pytest

import bank.main as bm
from agent import confirm, taxes
from agent.audit import audit
from agent.bank_client import BankClient
from agent.loop import Session
from agent.tools import ToolContext, ToolError, forecast, get_taxes, pay_tax, search_incoming
from bank.ids import make_iban

CID = 2000000020
FSZN_IBAN = make_iban("AKBB", "3602000000000000FSZN")  # синтетический счёт получателя для теста


@pytest.fixture(autouse=True)
def _iso():
    bm.bank.reset()
    audit.write_file = False


@pytest.fixture
def ctx():
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))
    return ToolContext(bank, Session("it"))


def say(ctx, text):
    ctx.session.messages.append({"role": "user", "content": [{"type": "text", "text": text}]})


def test_incoming_and_forecast(ctx):
    res, _, card = asyncio.run(search_incoming(ctx, {"date_from": "2026-11-01"}))
    assert res["count"] == 7 and res["total"] == 33920.5 and card["data"]["direction"] == "in"
    fc, _, _ = asyncio.run(forecast(ctx, {"horizon": "end_of_month"}))
    assert fc["scenario_extrapolated"]["projected_income"] > 0
    assert any("Поступления за 30 дней" in f for f in fc["facts"])


def test_osn_tax_from_actual_revenue(ctx):
    taxes.save_profile(CID, regime="osn")
    res, _, _ = asyncio.run(get_taxes(ctx, {}))
    inc = next(o for o in res["obligations"] if o["id"].startswith("osn-income"))
    assert inc["amount"] == 8547.28 and "фактическим поступлениям" in inc["basis"]  # 53 420,50 × 16%


def test_pay_tax_refuses_invented_requisites(ctx):
    taxes.save_profile(CID, regime="osn")
    say(ctx, "Заплати взносы в ФСЗН")
    with pytest.raises(ToolError):
        asyncio.run(pay_tax(ctx, {"tax": "fszn", "recipient_name": "ФСЗН", "recipient_unp": "100000000",
                                  "recipient_account": FSZN_IBAN}))


def test_pay_tax_full_flow_marks_paid(ctx):
    taxes.save_profile(CID, regime="osn")
    say(ctx, f"Заплати взносы в ФСЗН. Получатель Управление ФСЗН, УНП 100000000, счёт {FSZN_IBAN}, БИК AKBBBY2X, "
             "код платежа 05101")
    res, _, _ = asyncio.run(pay_tax(ctx, {"tax": "fszn", "recipient_name": "Управление ФСЗН", "recipient_unp": "100000000",
                                          "recipient_account": FSZN_IBAN, "bank_bic": "AKBBBY2X", "budget_code": "05101"}))
    codes = {w["code"] for w in res["warnings"]}
    assert res["amount"] == 3603.6 and res["can_confirm"] and "TAX_PAYMENT" in codes and "TAX_RESERVE" not in codes
    assert "Код платежа в бюджет 05101" in res["purpose"]
    s = ctx.session
    asyncio.run(confirm.start(s, ctx.bank, channel="test"))
    code = bm.bank.otp[res["document_id"]]["code"]
    evs = asyncio.run(confirm.submit_code(s, ctx.bank, code, channel="test"))
    assert any(e["type"] == "payment_update" for e in evs)
    assert "fszn-2026" in taxes.get_profile(CID)["paid"]
