"""Сквозные сценарии агента на MockLLM + mock-банк (ASGI, без сети и ключей)."""
import asyncio
import re

import httpx
import pytest

import bank.main as bm
from agent.audit import audit
from agent.bank_client import BankClient
from agent.llm import MockLLM
from agent.loop import Session, run_turn
from agent.tools import TOOL_DEFS, ToolContext, ToolError, prepare_payment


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


def events(session, name):
    return [e for e in audit.session(session.id) if e["event"] == name]


def test_no_send_tool():
    assert not any(w in t["name"] for t in TOOL_DEFS for w in ("sign", "send", "confirm", "transfer"))


def test_forecast_has_facts_assumptions_gaps(bank):
    s = Session("f")
    evs = turn(s, bank, "Хватит ли мне денег до конца месяца?")
    card = next(e for e in evs if e["type"] == "card" and e["kind"] == "forecast")["data"]
    assert card["balance"] == 44780.0  # 24950 + 19830 по двум счетам Васина
    assert card["facts"] and card["assumptions"] and card["gaps"]
    assert card["sources"] and all(src["request_id"] for src in card["sources"])
    assert evs[-1]["type"] == "final"


def _prepare_alfa(s, bank):
    evs = turn(s, bank, "Повтори последний платёж Альфе")
    return evs, next(e for e in evs if e["type"] == "card" and e["kind"] == "payment_draft")["data"]


def test_repeat_payment_then_sms_confirm(bank):
    s = Session("p")
    evs, draft = _prepare_alfa(s, bank)
    assert draft["status"] == "Готов к подписанию" and draft["can_confirm"]
    assert draft["amount"] == 840.5 and draft["counterparty"] == "ООО Альфа"  # самый свежий платёж Альфе (12.11)
    assert "Подтвердите отправку" in evs[-1]["text"]
    assert events(s, "draft_prepared") and events(s, "confirmation_requested")

    # «да» обрабатывает код, модель не вызывается
    llm_before = len(events(s, "llm_call"))
    evs = turn(s, bank, "да")
    sms = next(e for e in evs if e["type"] == "sms")
    code = re.search(r"\b(\d{6})\b", sms["sms_text"]).group(1)
    assert len(events(s, "llm_call")) == llm_before
    assert events(s, "confirmation_given")[0]["channel"] == "chat_text"
    assert "code" not in str(events(s, "otp_issued"))  # секрет не в журнале
    assert bm.bank.get_document(2000000020, draft["document_id"])["status"]["id"] == 17010  # ещё не отправлен

    wrong = "000000" if code != "000000" else "111111"
    evs = turn(s, bank, wrong)
    assert evs[0]["type"] == "otp_error" and evs[0]["attempts_left"] == 2
    evs = turn(s, bank, code)
    upd = next(e for e in evs if e["type"] == "payment_update")["document"]
    assert upd["status"] == "Принят банком" and upd["reference"]
    signed = events(s, "payment_signed")
    assert signed and signed[0]["sign_type"] == "OTP_SMS" and s.pending_draft is None


def test_no_and_silence_never_send(bank):
    s = Session("n")
    _, draft = _prepare_alfa(s, bank)
    turn(s, bank, "Покажи платежи Гамме")  # «молчание» по черновику — другой вопрос
    assert bm.bank.get_document(2000000020, draft["document_id"])["status"]["id"] == 17010
    assert s.pending_draft  # всё ещё ждёт
    evs = turn(s, bank, "нет")
    assert any(e["type"] == "payment_update" and e["document"].get("declined") for e in evs)
    assert events(s, "confirmation_declined") and s.pending_draft is None
    assert bm.bank.get_document(2000000020, draft["document_id"])["status"]["id"] == 17010  # не подписан


def test_api_500_is_explained(bank):
    s = Session("e")
    bm.bank.add_fault("documents", 500, 1)
    evs = turn(s, bank, "Найди платежи Бете")
    assert any(e["type"] == "tool_result" and not e["ok"] for e in evs)
    assert "временно не ответил" in evs[-1]["text"]
    assert any(e["status"] == 500 for e in events(s, "api_call"))


def test_ambiguous_request_asks(bank):
    s = Session("a")
    evs = turn(s, bank, "переведи денег")
    assert evs[-1]["type"] == "clarify" and "сумму и получателя" in evs[-1]["question"]


def test_validation_and_traps(bank):
    s = Session("v")
    ctx = ToolContext(bank, s)
    base = {"counterparty_name": "ООО Гамма", "counterparty_unp": "200000103",
            "counterparty_account": "BY02BPSB30121962750139330000", "bank_bic": "BPSBBY2X", "purpose": "Оплата по счёту"}
    with pytest.raises(ToolError, match="больше нуля"):
        asyncio.run(prepare_payment(ctx, {**base, "amount": -10}))
    with pytest.raises(ToolError, match="Не хватает"):
        asyncio.run(prepare_payment(ctx, {"counterparty_name": "ООО Гамма", "amount": 10}))
    # счёт из истории не совпадает со справочником (у Гаммы в справочнике …350000)
    res, _, _ = asyncio.run(prepare_payment(ctx, {**base, "amount": 100}))
    assert "ACCOUNT_NOT_IN_DIRECTORY" in {w["code"] for w in res["warnings"]}
    # у Беты в справочнике/истории IBAN с неверным контрольным ключом → банк отвечает 422, агент объясняет
    with pytest.raises(ToolError, match="неверный контрольный ключ"):
        asyncio.run(prepare_payment(ctx, {**base, "counterparty_name": "ООО Бета", "counterparty_unp": "200000102",
                                          "counterparty_account": "BY02BPSB30121962750118273645", "amount": 100}))


def test_why_uses_audit(bank):
    s = Session("w")
    turn(s, bank, "Найди последний платёж Гамме")
    evs = turn(s, bank, "Почему ты так решил?")
    assert "GET /api/v1/clients/2000000020/documents" in evs[-1]["text"]


def test_repeat_ignores_own_drafts(bank):
    s = Session("r")
    _prepare_alfa(s, bank)
    turn(s, bank, "нет")
    _, draft2 = _prepare_alfa(s, bank)
    rep = next(w for w in draft2["warnings"] if w["code"] == "REPEAT_OF")
    assert "2026-11-12" in rep["message"]  # образец — исполненный платёж, а не вчерашний черновик


def test_empty_period_suggests_latest_outside(bank):
    from agent.tools import search_payments
    res, _, _ = asyncio.run(search_payments(ToolContext(bank, Session("o")),
                                            {"counterparty": "Альфе", "date_from": "2026-11-17", "date_to": "2026-11-24"}))
    assert res["count"] == 0 and res["empty_hint"]["latest_outside_period"][0]["document_id"] == 20095193


def test_forecast_end_of_month_computed_by_code(bank):
    from agent.tools import forecast
    res, _, _ = asyncio.run(forecast(ToolContext(bank, Session("m")), {"horizon": "end_of_month"}))
    assert res["until"] == "2026-11-30" and res["days_left"] == 7


GAMMA = {"counterparty_name": "ООО Гамма", "counterparty_unp": "200000103",
         "counterparty_account": "BY02BPSB30121962750139330000", "bank_bic": "BPSBBY2X", "purpose": "Оплата по счёту"}


@pytest.mark.parametrize("extra,msg", [
    ({"amount": 999999999999}, "вне допустимого диапазона"),
    ({"amount": 0}, "больше нуля"),
    ({"amount": 500, "currency": "ABC"}, "не поддерживается"),
    ({"amount": 500, "date": "2026-11-23"}, "уже прошла"),
    ({"amount": 500, "counterparty_account": "BY12"}, "IBAN"),
    ({"amount": 500, "counterparty_unp": "12"}, "9 цифр"),
])
def test_nonstandard_financial_inputs(bank, extra, msg):
    with pytest.raises(ToolError, match=msg):
        asyncio.run(prepare_payment(ToolContext(bank, Session("x")), {**GAMMA, **extra}))
    assert len(bm.bank.documents) == 30  # ни одного мусорного черновика в банке


def test_byn_aliases_and_future_date_ok(bank):
    res, _, _ = asyncio.run(prepare_payment(ToolContext(bank, Session("y")),
                                            {**GAMMA, "amount": 500, "currency": "руб.", "date": "2026-11-27"}))
    assert res["date"] == "2026-11-27"


def test_repeated_command_reuses_draft(bank):
    s = Session("rep")
    _, d1 = _prepare_alfa(s, bank)
    _, d2 = _prepare_alfa(s, bank)
    assert d1["document_id"] == d2["document_id"]
    assert sum(1 for d in bm.bank.documents if d["status"]["id"] == 17010) == 1


def test_closed_account_blocks(bank):
    # у клиента 2000000022 единственный счёт отсутствует в АБС (в таблице балансов — чужой счёт)
    s = Session("z", client_id=2000000022)
    res, _, _ = asyncio.run(prepare_payment(ToolContext(bank, s), {**GAMMA, "amount": 10}))
    assert "ACCOUNT_NOT_IN_ABS" in {w["code"] for w in res["warnings"]} and not res["can_confirm"]


def test_model_invented_filters_are_ignored(bank):
    """Модель подставила период и получателя, которых пользователь не называл, — код их отбрасывает."""
    from agent.tools import repeat_last_payment, search_payments
    s = Session("inv")
    s.messages.append({"role": "user", "content": [{"type": "text", "text": "Найди мой последний платёж"}]})
    ctx = ToolContext(bank, s)
    res, _, _ = asyncio.run(search_payments(ctx, {"date_from": "2026-11-24", "date_to": "2026-11-24"}))
    assert res["count"] > 0
    s.messages.append({"role": "user", "content": [{"type": "text", "text": "Повтори последний платёж"}]})
    res, _, _ = asyncio.run(repeat_last_payment(ctx, {"counterparty": "Сервис-Технологии"}))
    assert res["counterparty"] and res["based_on"]["document_id"]
    s.messages.append({"role": "user", "content": [{"type": "text", "text": "Платежи за вчера"}]})
    res, _, _ = asyncio.run(search_payments(ctx, {"date_from": "2026-11-23", "date_to": "2026-11-23"}))
    assert res["filters"]["api"].get("dateFrom") == "2026-11-23"  # период назван — применяем
