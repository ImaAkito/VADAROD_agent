"""OCR фото счетов (Tesseract). Пропускается, если Tesseract не установлен."""
import asyncio
import base64
from pathlib import Path

import httpx
import pytest

import bank.main as bm
from agent import ocr
from agent.audit import audit
from agent.bank_client import BankClient
from agent.documents import analyze
from agent.ocr import normalize_ibans
from agent.tools import ToolContext, pay_document
from agent.loop import Session

PH = Path(__file__).resolve().parent.parent / "demo" / "invoices" / "photos"
needs_ocr = pytest.mark.skipif(not ocr.available(), reason="Tesseract не установлен")


def test_iban_normalization_from_ocr_noise():
    assert "BY02BPSB30121962750139330000" in normalize_ibans("IBAN: ВУО2ВР$ВЗО1 21962750139330000 |")
    assert "BY02BPSB30121962750139330000" in normalize_ibans("IBAN: BY02BPSB30121 962750139330000")


@pytest.fixture(scope="module", autouse=True)
def photos():
    if not (PH / "p01_alfa_ok.jpg").exists():
        from scripts.make_invoice_photos import main
        main()


def _doc(name):
    return analyze(name, (PH / name).read_bytes(), {}, kind="image")


@needs_ocr
@pytest.mark.parametrize("name,ok,code", [
    ("p01_alfa_ok.jpg", True, "FROM_PHOTO"),
    ("p03_upside_down.jpg", True, "ROTATED"),
    ("p04_blurry.jpg", False, "BLURRY"),
    ("p05_too_small.jpg", False, "TOO_SMALL"),
])
def test_photo_checks(name, ok, code):
    r = _doc(name)
    assert r["ok"] is ok and code in {c["code"] for c in r["checks"]}


@needs_ocr
def test_photo_invoice_fields_and_changed_iban_flag():
    bm.bank.reset()
    audit.write_file = False
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))
    s = Session("photo")
    s.last_document = _doc("p02_alfa_changed_iban.jpg")
    inv = s.last_document["invoices"][0]
    assert (inv["seller"], inv["unp"], inv["totals"]) == ("ООО Альфа", "200000101", [1250.0])
    res, _, _ = asyncio.run(pay_document(ToolContext(bank, s), {}))
    assert "ACCOUNT_NOT_IN_DIRECTORY" in {w["code"] for w in res["warnings"]}


@needs_ocr
def test_photo_through_agent_loop():
    from agent.llm import MockLLM
    from agent.loop import run_turn
    import agent.config as cfg
    bm.bank.reset()
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))
    old = cfg.LLM_MODE
    cfg.LLM_MODE = "local"
    try:
        att = {"name": "p01.jpg", "media_type": "image/jpeg",
               "data_base64": base64.b64encode((PH / "p01_alfa_ok.jpg").read_bytes()).decode()}

        async def go():
            return [e async for e in run_turn(Session("pl"), MockLLM(), bank, "sys", "Оплати", att)]
        evs = asyncio.run(go())
    finally:
        cfg.LLM_MODE = old
    assert any(e["type"] == "card" and e["kind"] == "document" for e in evs)
    assert any(e["type"] == "card" and e["kind"] == "payment_draft" for e in evs)
