"""Подбор зарплатной программы: считает код, без «примерно»."""
import asyncio

import httpx
import pytest

import bank.main as bm
from agent.bank_client import BankClient
from agent.loop import Session
from agent.salary import compare
from agent.tools import ToolContext, ToolError, compare_salary_programs


def test_depends_on_rate_without_offer():
    r = compare(6000)
    assert r["best"] is None and r["breakeven_rate"] == 0.667  # 40 / 6000
    assert r["options"][1]["cost_range"] == [0.6, 120.0]


def test_offered_rate_picks_cheaper():
    assert compare(6000, offered_rate=0.5)["best"] == "biznes_plus"   # 30 < 40
    assert compare(6000, offered_rate=1.0)["best"] == "vmeste"        # 60 > 40


def test_extremes_and_existing_rko():
    assert compare(500_000)["best"] == "vmeste"      # даже 0,01% = 50 > 40
    assert compare(1_500)["best"] == "biznes_plus"   # даже 2% = 30 < 40
    r = compare(6000, current_rko_fee=30)            # уже платит 30 → переход стоит 10
    assert r["options"][0]["cost_month"] == 10.0 and r["breakeven_rate"] == 0.167


def test_card_choice_and_atm_overlimit():
    r = compare(6000, young=True, cash_other_atm=200)
    assert r["employee_card"]["id"] == "youth"
    r = compare(6000, cash_other_atm=2000)
    assert r["employee_card"]["id"] == "sbercard" and "4%" in r["card_notes"][0]


def test_rejects_bad_input():
    with pytest.raises(ValueError):
        compare(0)
    with pytest.raises(ValueError):
        compare(6000, offered_rate=5)  # вне тарифа 0,01–2%


def test_tool_returns_card():
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))
    ctx = ToolContext(bank, Session("sal"))
    res, summary, card = asyncio.run(compare_salary_programs(ctx, {"payroll_month": 6000, "offered_rate_percent": 0.5}))
    assert card["kind"] == "salary" and "Бизнес+" in summary
    with pytest.raises(ToolError):
        asyncio.run(compare_salary_programs(ctx, {"payroll_month": -1}))


def test_rate_taken_from_user_words_if_model_drops_it():
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))
    s = Session("sal2")
    s.messages.append({"role": "user", "content": [{"type": "text", "text": "Фонд 6000, банк предлагает 0,5% за зачисление"}]})
    res, _, _ = asyncio.run(compare_salary_programs(ToolContext(bank, s), {"payroll_month": 6000}))
    assert res["offered_rate"] == 0.5 and res["best"] == "biznes_plus"
