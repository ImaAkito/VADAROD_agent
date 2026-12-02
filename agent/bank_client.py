"""HTTP-клиент к банковскому API по спецификации Vadarod.

Каждый вызов: Authorization + X-Request-ID (UUID) (+ X-Idempotency-Key для создания и подписи),
замер времени и запись в журнал аудита. Агенту всё равно, mock это или реальный банк — смена BANK_BASE_URL.
"""
import base64
import time
import uuid

import httpx

from agent import config
from agent.audit import audit


class BankAPIError(Exception):
    def __init__(self, status: int, code: str, message: str, request_id: str, endpoint: str, extra: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.request_id, self.endpoint, self.extra = request_id, endpoint, extra or {}


class BankClient:
    def __init__(self, base_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(base_url=base_url or config.BANK_BASE_URL, timeout=15.0,
                                         transport=transport)

    async def _req(self, method: str, path: str, *, params: dict | None = None, json: dict | None = None,
                   idempotency_key: str | None = None, audit_body: bool = True):
        rid = str(uuid.uuid4())
        headers = {"Authorization": f"Bearer {config.BANK_TOKEN}", "X-Request-ID": rid}
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key
        params = {k: v for k, v in (params or {}).items() if v is not None}
        t0 = time.monotonic()
        endpoint = f"{method} {path}"
        try:
            r = await self._client.request(method, path, params=params or None, json=json, headers=headers)
        except httpx.HTTPError as e:
            audit.record("api_call", method=method, path=path, params=params, request_id=rid, status=None,
                         ok=False, error="NETWORK", message=str(e)[:200], ms=round((time.monotonic() - t0) * 1000))
            raise BankAPIError(0, "NETWORK", "Банковский сервис недоступен (нет соединения)", rid, endpoint) from e
        ms = round((time.monotonic() - t0) * 1000)
        try:
            body = r.json()
        except ValueError:
            body = {"message": r.text[:300]}
        entry = {"method": method, "path": path, "params": params, "request_id": rid, "status": r.status_code,
                 "ok": r.status_code < 400, "ms": ms}
        if idempotency_key:
            entry["idempotency_key"] = idempotency_key
        if json is not None and audit_body:
            entry["body"] = json
        if r.status_code >= 400:
            err = body.get("error")
            code = (err.get("code") if isinstance(err, dict) else err) or "HTTP_ERROR"
            msg = (err.get("message") if isinstance(err, dict) else None) or body.get("message") or str(body)[:300]
            extra = {k: v for k, v in body.items() if k not in ("timestamp", "status", "error", "message", "path",
                                                                 "requestId")}
            audit.record("api_call", **entry, error=code, message=msg)
            raise BankAPIError(r.status_code, code, msg, rid, endpoint, extra)
        audit.record("api_call", **entry)
        return body

    # --- спецификация
    async def client(self, cid: int):
        return await self._req("GET", f"/api/v1/clients/{cid}")

    async def balance(self, iban: str):
        return await self._req("GET", f"/api/v1/accounts/{iban}/balance")

    async def counterparties(self, cid: int, unp: str | None = None, name: str | None = None):
        return await self._req("GET", f"/api/v1/clients/{cid}/counterparties", params={"unp": unp, "name": name})

    async def incoming(self, cid: int, date_from: str | None = None, date_to: str | None = None):
        """MOCK EXT: входящие платежи (выручка)."""
        return await self._req("GET", f"/api/v1/clients/{cid}/incoming",
                               params={"dateFrom": date_from, "dateTo": date_to})

    async def documents(self, cid: int, **params):
        """Все страницы документов (limit=100, пагинация offset)."""
        out, offset = [], 0
        while True:
            page = await self._req("GET", f"/api/v1/clients/{cid}/documents",
                                   params={**params, "limit": 100, "offset": offset})
            out += page
            if len(page) < 100:
                return out
            offset += 100

    async def document(self, cid: int, doc_id: int):
        return await self._req("GET", f"/api/v1/clients/{cid}/documents/{doc_id}")

    async def create_document(self, cid: int, idempotency_key: str):
        return await self._req("POST", f"/api/v1/clients/{cid}/documents", idempotency_key=idempotency_key,
                               json={"docType": "PAYDOCBY", "serviceType": "MOBILE_CLIENT",
                                     "customerCreatorId": config.CUSTOMER_CREATOR_ID})

    async def patch_document(self, cid: int, doc_id: int, attributes: dict):
        return await self._req("PATCH", f"/api/v1/clients/{cid}/documents/{doc_id}",
                               json={"attributes": [{"enumName": k, "value": v} for k, v in attributes.items()]})

    async def sign(self, cid: int, doc_id: int, code: str, idempotency_key: str):
        body = {"signerId": config.CUSTOMER_CREATOR_ID, "signType": "OTP_SMS",
                "signature": base64.b64encode(code.encode()).decode()}
        # тело с кодом в журнал не пишем
        return await self._req("POST", f"/api/v1/clients/{cid}/documents/{doc_id}/sign", json=body,
                               idempotency_key=idempotency_key, audit_body=False)

    # --- mock-ext
    async def request_otp(self, cid: int, doc_id: int):
        return await self._req("POST", f"/api/v1/clients/{cid}/documents/{doc_id}/otp")

    async def list_clients(self):
        return await self._req("GET", "/api/v1/clients")

    async def admin(self, method: str, path: str, json: dict | None = None):
        r = await self._client.request(method, path, json=json)
        r.raise_for_status()
        return r.json()

    async def aclose(self):
        await self._client.aclose()
