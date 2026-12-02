"""Соответствие mock-банка спецификации Vadarod."""
import base64
import uuid

import pytest
from fastapi.testclient import TestClient

import bank.main as bm

C = 2000000020


def H(idem=False):
    h = {"Authorization": "Bearer test", "X-Request-ID": str(uuid.uuid4())}
    if idem:
        h["X-Idempotency-Key"] = str(uuid.uuid4())
    return h


@pytest.fixture
def api():
    bm.bank.reset()
    return TestClient(bm.app, base_url="http://127.0.0.1:8001")


def test_headers_required(api):
    assert api.get(f"/api/v1/clients/{C}").status_code == 401
    assert api.get(f"/api/v1/clients/{C}", headers={"Authorization": "x"}).status_code == 400
    assert api.get("/api/v1/clients/abc", headers=H()).status_code == 400


def test_client_and_404_format(api):
    r = api.get(f"/api/v1/clients/{C}", headers=H())
    assert r.status_code == 200 and r.json()["unp"] == "791006979" and len(r.json()["accounts"]) == 2
    e = api.get("/api/v1/clients/1999999999", headers=H()).json()
    assert e["status"] == 404 and e["path"] and "не найден" in e["message"]


def test_balance_owner_rule_and_error_format(api):
    r = api.get("/api/v1/accounts/BY02BPSB30121962750139330010/balance", headers=H()).json()
    assert r["clientId"] == C and r["balance"] == "24950.00" and r["currency"]["alphaCode"] == "BYN"
    # у клиента 2000000022 в таблице балансов чужой счёт → его собственный счёт не найден
    e = api.get("/api/v1/accounts/BY66BPSB30121962750139330012/balance", headers=H())
    assert e.status_code == 404 and e.json()["error"]["code"] == "ACCOUNT_NOT_FOUND"
    assert api.get("/api/v1/accounts/XX12/balance", headers=H()).status_code == 400


def test_counterparties_filters_and_traps(api):
    all_ = api.get(f"/api/v1/clients/{C}/counterparties", headers=H()).json()
    assert {c["counterparty_id"] for c in all_} == {"CP-001", "CP-002", "CP-003"}
    assert [c["name"] for c in api.get(f"/api/v1/clients/{C}/counterparties", params={"name": "гамм"},
                                       headers=H()).json()] == ["ООО Гамма"]
    # CP-007 в справочнике дважды с разными счетами; CP-008 есть в связях, но отсутствует в справочнике
    nef = api.get("/api/v1/clients/2000000030/counterparties", headers=H()).json()
    assert sum(c["counterparty_id"] == "CP-007" for c in nef) == 2
    assert not any(c["counterparty_id"] == "CP-008" for c in nef)


def test_documents_filters(api):
    docs = api.get(f"/api/v1/clients/{C}/documents", params={"dateFrom": "2026-11-13", "dateTo": "2026-11-17"},
                   headers=H()).json()
    assert {d["id"] for d in docs} == {20095194, 20095195, 20095196}
    assert len(api.get(f"/api/v1/clients/{C}/documents", params={"isFavorite": True}, headers=H()).json()) == 2
    assert api.get(f"/api/v1/clients/{C}/documents", params={"dateFrom": "2026-13-01"}, headers=H()).status_code == 400
    assert api.get(f"/api/v1/clients/{C}/documents", params={"limit": 2, "offset": 1}, headers=H()).json()[0]["id"] \
        == 20095196


def _draft(api, attrs):
    h = H(idem=True)
    r = api.post(f"/api/v1/clients/{C}/documents", headers=h,
                 json={"docType": "PAYDOCBY", "serviceType": "MOBILE_CLIENT", "customerCreatorId": 30700047})
    assert r.status_code == 201 and r.headers["Location"].endswith(str(r.json()["id"]))
    doc_id = r.json()["id"]
    # идемпотентность: тот же ключ и тело → тот же id; другое тело → 409
    assert api.post(f"/api/v1/clients/{C}/documents", headers=h, json={"docType": "PAYDOCBY",
                    "serviceType": "MOBILE_CLIENT", "customerCreatorId": 30700047}).json()["id"] == doc_id
    assert api.post(f"/api/v1/clients/{C}/documents", headers=h, json={"docType": "PAYDOCBY",
                    "serviceType": "INTERNET_CLIENT", "customerCreatorId": 30700047}).status_code == 409
    p = api.patch(f"/api/v1/clients/{C}/documents/{doc_id}", headers=H(),
                  json={"attributes": [{"enumName": k, "value": v} for k, v in attrs.items()]})
    return doc_id, p


GOOD = {"COMMON_COLUMNS_AMOUNT": "1250.00", "PAYMENT_PURPOSE": "Оплата по договору № 12 от 02.11.2026 за товары",
        "COMMON_COLUMNS_CUSTOMER_ACCOUNT": "BY02BPSB30121962750139330010", "COMMON_COLUMNS_CONTRAGENT": "ООО Альфа",
        "COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER": "200000101",
        "COMMON_COLUMNS_CONTRAGENT_ACCOUNT": "BY02BPSB30121962750139330000",
        "COMMON_COLUMNS_CONTRAGENT_BANK_BIC": "BPSBBY2X", "CONTRAGENT_BANK_NAME": "ОАО 'СБЕР БАНК' Г.МИНСК"}


def test_patch_validation(api):
    _, p = _draft(api, {**GOOD, "COMMON_COLUMNS_AMOUNT": "-5.00"})
    assert p.status_code == 422 and "больше нуля" in p.json()["message"]
    _, p = _draft(api, {**GOOD, "COMMON_COLUMNS_CONTRAGENT_ACCOUNT": "BY02BPSB30121962750118273645"})
    assert p.status_code == 422 and "контрольный ключ" in p.json()["message"]
    doc_id, p = _draft(api, {"COMMON_COLUMNS_AMOUNT": "10.00"})
    assert p.json()["status"]["name"] == "Черновик" and "получатель" in p.json()["status"]["businessDescription"]
    ro = api.patch(f"/api/v1/clients/{C}/documents/{doc_id}", headers=H(),
                   json={"attributes": [{"enumName": "COMMON_COLUMNS_CUSTOMER_UNP", "value": "1"}]})
    assert ro.status_code == 400


def test_full_flow_otp_sign(api):
    doc_id, p = _draft(api, GOOD)
    assert p.status_code == 200 and p.json()["status"]["id"] == 17010
    otp = api.post(f"/api/v1/clients/{C}/documents/{doc_id}/otp", headers=H()).json()
    code = otp["simulatedSms"].split()[1]
    assert len(code) == 6 and code.isdigit()
    sign_url = f"/api/v1/clients/{C}/documents/{doc_id}/sign"
    bad = api.post(sign_url, headers=H(idem=True), json={"signerId": 30700047, "signType": "OTP_SMS",
                                                          "signature": base64.b64encode(b"000000").decode()})
    if code != "000000":
        assert bad.status_code == 422 and bad.json()["attemptsLeft"] == 2
    h = H(idem=True)
    body = {"signerId": 30700047, "signType": "OTP_SMS", "signature": base64.b64encode(code.encode()).decode()}
    ok = api.post(sign_url, headers=h, json=body)
    assert ok.status_code == 200 and ok.json()["status"]["name"] == "Принят банком"
    assert api.post(sign_url, headers=h, json=body).json()["id"] == doc_id  # идемпотентно
    bal = api.get("/api/v1/accounts/BY02BPSB30121962750139330010/balance", headers=H()).json()["balance"]
    assert bal == "23700.00"
    # после подписания редактировать нельзя
    assert api.patch(f"/api/v1/clients/{C}/documents/{doc_id}", headers=H(),
                     json={"attributes": [{"enumName": "PAYMENT_PURPOSE", "value": "x"}]}).status_code == 409


def test_fault_injection(api):
    api.post("/admin/faults", json={"target": "documents", "status": 500, "times": 1})
    assert api.get(f"/api/v1/clients/{C}/documents", headers=H()).status_code == 500
    assert api.get(f"/api/v1/clients/{C}/documents", headers=H()).status_code == 200
