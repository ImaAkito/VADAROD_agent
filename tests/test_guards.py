"""Предохранители вокруг модели: предпроверка денежных команд и запрет «выдуманных» цифр."""
import asyncio
import json
from types import SimpleNamespace as NS

import httpx
import pytest

import bank.main as bm
from agent.audit import audit
from agent.bank_client import BankClient
from agent.guards import collect_numbers, precheck, ungrounded
from agent.loop import Session, run_turn


@pytest.mark.parametrize("text,code", [
    ("Переведи Альфе 500 ABC", "UNSUPPORTED_CURRENCY"),
    ("оплати Гамме 100 долларов", "UNSUPPORTED_CURRENCY"),
    ("Переведи Гамме 999999999999 рублей", "AMOUNT_OUT_OF_RANGE"),
    ("Переведи Альфе минус 500", "NEGATIVE_AMOUNT"),
    ("Переведи Альфе -500 BYN", "NEGATIVE_AMOUNT"),
    ("Оплати Гамме 300 рублей вчерашним числом", "PAST_DATE"),
])
def test_precheck_blocks(text, code):
    assert precheck(text)["code"] == code


@pytest.mark.parametrize("text", ["Покажи баланс", "Переведи Альфе 500 рублей", "Повтори последний платёж Гамме",
                                  "Найди платежи за вчера"])
def test_precheck_passes_normal(text):
    assert precheck(text) is None


def test_ungrounded_detects_invented_amounts_but_not_dates():
    known = set()
    collect_numbers({"balance": 24950.0, "items": [{"amount": 4200.0}]}, known)
    assert ungrounded("Остаток 12 500,00 BYN", known, False)
    assert ungrounded("Остаток 24 950,00 BYN, платёж 18.11.2026 на 4 200.00 BYN", known, False) is None
    assert ungrounded("Черновик платежа подготовлен. Подтвердите отправку.", known, False)
    assert ungrounded("Черновик платежа подготовлен.", known, True) is None


class HallucinatingLLM:
    """1-й ответ — выдуманный остаток, 2-й — вызов инструмента, 3-й — ответ по данным."""

    def __init__(self):
        self.n = 0

    async def create(self, system, messages, tools):
        self.n += 1
        if self.n == 1:
            return NS(content=[NS(type="text", text="Остаток на счёте: 12 500,00 BYN.")], stop_reason="end_turn", usage=None)
        if self.n == 2:
            assert "Служебно" in json.dumps(messages[-1]["content"], ensure_ascii=False)
            return NS(content=[NS(type="tool_use", id="t1", name="get_accounts", input={})], stop_reason="tool_use",
                      usage=None)
        return NS(content=[NS(type="text", text="Остаток: 44 780,00 BYN.")], stop_reason="end_turn", usage=None)


def test_hallucinated_answer_is_not_shown():
    bm.bank.reset()
    audit.write_file = False
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))
    llm = HallucinatingLLM()

    async def go():
        return [e async for e in run_turn(Session("h"), llm, bank, "sys", "Покажи баланц")]
    evs = asyncio.run(go())
    finals = [e["text"] for e in evs if e["type"] == "final"]
    assert finals == ["Остаток: 44 780,00 BYN."] and "12 500" not in json.dumps(evs, ensure_ascii=False)
    assert any(e["event"] == "error" and e.get("where") == "grounding" for e in audit.session("h"))


def test_guard_answers_without_model():
    bm.bank.reset()
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))

    class NoLLM:
        async def create(self, *a):
            raise AssertionError("модель не должна вызываться")

    async def go():
        return [e async for e in run_turn(Session("g"), NoLLM(), bank, "sys", "Переведи Альфе 500 ABC")]
    evs = asyncio.run(go())
    assert "BYN" in evs[-1]["text"]


def test_typos_fixed_but_names_kept():
    from agent.guards import fix_typos
    assert fix_typos("Покажи баланц")[0] == "Покажи баланс"
    assert fix_typos("найди последний платёж Гамме")[0] == "найди последний платёж Гамме"
    assert fix_typos("повтари платеж Альфе")[0] == "повтори платеж Альфе"


def test_false_draft_claim_variants():
    assert ungrounded("Черновик оплаты документа подготовлен. Подтвердите.", set(), False)
    assert ungrounded("Черновик платежа подготовлен.", set(), False)


def test_typo_fixer_keeps_real_words():
    from agent.guards import fix_typos
    assert fix_typos("зарплаты в месяц 6000, я заплатил налог")[1] == []
    assert fix_typos("покажи баланц")[0] == "покажи баланс"


def test_forecast_fallback_when_model_invents_numbers():
    """Модель дважды отвечает выдуманной суммой без forecast — код сам считает прогноз и показывает его итог."""
    import asyncio
    import httpx
    import bank.main as bm
    from agent.audit import audit
    from agent.bank_client import BankClient
    from agent.llm import _resp, _text
    from agent.loop import Session, run_turn

    class Liar:
        async def create(self, system, messages, tools):
            return _resp(_text("Остаток 12 500,00 BYN, денег хватит."), stop="end_turn")

    bm.bank.reset()
    audit.write_file = False
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))

    async def go():
        return [e async for e in run_turn(Session("liar"), Liar(), bank, "sys", "Хватит ли мне денег до конца месяца?")]
    evs = asyncio.run(go())
    assert any(e["type"] == "card" and e["kind"] == "forecast" for e in evs)
    final = next(e for e in evs if e["type"] == "final")["text"]
    assert "12 500" not in final and "44 780" in final


def test_number_words_from_user_are_known():
    from agent.guards import collect_numbers, ungrounded
    from agent.voice import words_to_numbers
    known = set()
    collect_numbers([float(n) for n in words_to_numbers("Переведи двадцать пять")], known)
    assert ungrounded("Кому перевести 25 BYN?", known, False) is None
