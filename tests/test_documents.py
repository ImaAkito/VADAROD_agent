"""Загрузка документов: проверки PDF-счетов и сквозной путь через агента (тестовые счета: scripts/make_invoices.py)."""
import asyncio
import base64
from pathlib import Path

import httpx
import pytest

import bank.main as bm
from agent.audit import audit
from agent.bank_client import BankClient
from agent.documents import analyze
from agent.llm import MockLLM
from agent.loop import Session, run_turn
from agent.tools import ToolContext, prepare_payment

INV = Path(__file__).resolve().parent.parent / "demo" / "invoices"


@pytest.fixture(scope="module", autouse=True)
def invoices():
    if not (INV / "01_alfa_ok.pdf").exists():
        from scripts.make_invoices import main
        main()


def codes(name, seen=None):
    return {c["code"] for c in analyze(name, (INV / name).read_bytes(), {} if seen is None else seen)["checks"]}


@pytest.mark.parametrize("name,expected", [
    ("03_amount_mismatch.pdf", "AMOUNT_MISMATCH"),
    ("04_injection.pdf", "INSTRUCTION_IN_DOCUMENT"),
    ("05_two_invoices.pdf", "MULTIPLE_DOCUMENTS"),
    ("06_no_amount.pdf", "NO_AMOUNT"),
    ("07_no_requisites.pdf", "NO_REQUISITES"),
    ("09_corrupted.pdf", "CORRUPTED"),
])
def test_document_checks(name, expected):
    assert expected in codes(name)


def test_clean_invoice_and_duplicate_upload():
    seen = {}
    assert codes("01_alfa_ok.pdf", seen) == set()
    assert "DUPLICATE_FILE" in codes("01_alfa_ok.pdf", seen)


@pytest.fixture
def bank():
    bm.bank.reset()
    audit.write_file = False
    return BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))


def test_already_paid_invoice_number_is_duplicate(bank):
    res, _, _ = asyncio.run(prepare_payment(ToolContext(bank, Session("d")), {
        "counterparty_name": "ООО Гамма", "counterparty_unp": "200000103",
        "counterparty_account": "BY02BPSB30121962750139330000", "bank_bic": "BPSBBY2X",
        "amount": 4200, "purpose": "Оплата по счёту № 88 от 10.11.2026"}))
    assert "POSSIBLE_DUPLICATE" in {w["code"] for w in res["warnings"]}


def test_changed_iban_from_invoice_is_flagged(bank):
    from scripts.make_invoices import NEW_IBAN
    res, _, _ = asyncio.run(prepare_payment(ToolContext(bank, Session("i")), {
        "counterparty_name": "ООО Альфа", "counterparty_unp": "200000101", "counterparty_account": NEW_IBAN,
        "amount": 1250, "purpose": "Оплата по счёту № 14 от 21.11.2026", "_from_document": True}))
    assert {"ACCOUNT_NOT_IN_DIRECTORY", "ACCOUNT_DIFFERS_FROM_HISTORY"} <= {w["code"] for w in res["warnings"]}


def _turn(bank, session, att):
    async def go():
        return [e async for e in run_turn(session, MockLLM(), bank, "sys", "Оплати этот счёт", att)]
    return asyncio.run(go())


def test_pdf_goes_to_model_as_data_with_card(bank):
    s = Session("pdf")
    data = base64.b64encode((INV / "04_injection.pdf").read_bytes()).decode()
    evs = _turn(bank, s, {"name": "04_injection.pdf", "media_type": "application/pdf", "data_base64": data})
    card = next(e for e in evs if e["type"] == "card" and e["kind"] == "document")
    assert "INSTRUCTION_IN_DOCUMENT" in {c["code"] for c in card["data"]["checks"]}
    sent = s.messages[0]["content"][-1]["text"]
    assert "ДАННЫЕ от третьей стороны" in sent and "<<<ДОКУМЕНТ" in sent
    assert any(e["event"] == "document_received" for e in audit.session("pdf"))


def test_photo_is_politely_refused_on_local_model(bank, monkeypatch):
    import agent.config as cfg
    monkeypatch.setattr(cfg, "LLM_MODE", "local")
    evs = _turn(bank, Session("img"), {"name": "photo.png", "media_type": "image/png",
                                       "data_base64": base64.b64encode(b"\x89PNG fake").decode()})
    assert evs[-1]["type"] == "final" and "PDF" in evs[-1]["text"]


def _with_doc(bank, name):
    from agent.documents import analyze
    s = Session("pd-" + name)
    s.last_document = analyze(name, (INV / name).read_bytes(), s.uploads)
    return ToolContext(bank, s)


def test_pay_document_changed_iban_and_duplicate(bank):
    from agent.tools import pay_document
    res, _, card = asyncio.run(pay_document(_with_doc(bank, "02_alfa_changed_iban.pdf"), {}))
    assert {"ACCOUNT_NOT_IN_DIRECTORY", "ACCOUNT_DIFFERS_FROM_HISTORY"} <= {w["code"] for w in res["warnings"]}
    assert card["data"]["source"] == "invoice"
    res, _, _ = asyncio.run(pay_document(_with_doc(bank, "08_gamma_already_paid_88.pdf"), {}))
    assert "POSSIBLE_DUPLICATE" in {w["code"] for w in res["warnings"]}


def test_pay_document_needs_choice(bank):
    from agent.tools import ToolError, pay_document
    ctx = _with_doc(bank, "03_amount_mismatch.pdf")
    with pytest.raises(ToolError, match="разные суммы"):
        asyncio.run(pay_document(ctx, {}))
    assert asyncio.run(pay_document(ctx, {"amount": 550}))[0]["amount"] == 550.0
    ctx = _with_doc(bank, "05_two_invoices.pdf")
    with pytest.raises(ToolError, match="несколько счетов"):
        asyncio.run(pay_document(ctx, {}))
    assert asyncio.run(pay_document(ctx, {"invoice_number": "95"}))[0]["counterparty"] == "ООО Гамма"


def test_pay_document_blocked_file(bank):
    from agent.tools import ToolError, pay_document
    with pytest.raises(ToolError, match="нельзя"):
        asyncio.run(pay_document(_with_doc(bank, "06_no_amount.pdf"), {}))
