"""In-memory имитация банковских сервисов Vadarod по выданной спецификации (mock).

Данные — bank/data/vadarod/*.json (синтетика организаторов, ловушки сохранены).
Расширения mock, которых нет в спецификации, помечены «MOCK EXT»:
- выдача одноразового SMS-кода для подписи OTP_SMS (в спецификации есть signType=OTP_SMS, но нет метода выдачи кода);
- список клиентов для выбора профиля в демо; инъекция сбоев; сброс данных.
"""
import base64
import binascii
import copy
import json
import os
import re
import secrets
import threading
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from itertools import count
from pathlib import Path

from bank.ids import IBAN_RE, is_valid_iban

DATA_DIR = Path(__file__).parent / "data" / "vadarod"

STATUSES = {
    17001: {"id": 17001, "name": "Черновик", "iconName": "Warning", "statusColor": "#9B9B9B"},
    17010: {"id": 17010, "name": "Готов к подписанию", "iconName": "InProgress", "statusColor": "#F5A623"},
    17020: {"id": 17020, "name": "Принят банком", "iconName": "InProgress", "statusColor": "#2B7DE9"},
    17041: {"id": 17041, "name": "Исполнен", "iconName": "Success", "statusColor": "#21A19A"},
    17050: {"id": 17050, "name": "Отклонен", "iconName": "Error", "statusColor": "#E5484D"},
}
DRAFT, READY, ACCEPTED, EXECUTED, REJECTED = 17001, 17010, 17020, 17041, 17050

EDITABLE = [
    "PAYMENT_TYPE", "PAYMENT_URGENCY", "CHARGES_TYPE", "COMMON_COLUMNS_DOC_DATE", "COMMON_COLUMNS_DOC_NUMBER",
    "COMMON_COLUMNS_CUSTOMER_ACCOUNT", "COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE", "COMMON_COLUMNS_AMOUNT",
    "PAYMENT_PURPOSE", "COMMON_COLUMNS_CONTRAGENT", "COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER",
    "COMMON_COLUMNS_CONTRAGENT_ACCOUNT", "CONTRAGENT_BANK_NAME", "COMMON_COLUMNS_CONTRAGENT_BANK_BIC",
    "COMMON_COLUMNS_CONTRAGENT_BANK_COUNTRY_CODE",
]
READ_ONLY = ["COMMON_COLUMNS_CUSTOMER_UNP", "COMMON_COLUMNS_DATE_RECEIVED", "COMMON_COLUMNS_DATE_EXECUTION",
             "COMMON_COLUMNS_DOC_REFERENCE"]
REQUIRED = {
    "COMMON_COLUMNS_AMOUNT": "сумма",
    "PAYMENT_PURPOSE": "назначение платежа",
    "COMMON_COLUMNS_CUSTOMER_ACCOUNT": "счёт списания",
    "COMMON_COLUMNS_CONTRAGENT": "получатель",
    "COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER": "УНП получателя",
    "COMMON_COLUMNS_CONTRAGENT_ACCOUNT": "счёт получателя",
    "COMMON_COLUMNS_CONTRAGENT_BANK_BIC": "БИК банка получателя",
}
OTP_TTL_SEC = 300
OTP_ATTEMPTS = 3
OTP_MAX_ISSUES = 5  # новых кодов на один документ: иначе код перебирается сериями по 3 попытки


class ApiError(Exception):
    """Ошибка API. Формат тела выбирает main.py по эндпоинту (как в спецификации)."""

    REASONS = {400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 409: "Conflict",
               422: "Unprocessable Entity", 500: "Internal Server Error", 502: "Bad Gateway", 504: "Gateway Timeout"}

    def __init__(self, status: int, message: str, code: str | None = None, extra: dict | None = None):
        super().__init__(message)
        self.status, self.message, self.code, self.extra = status, message, code, extra or {}


def demo_now() -> datetime:
    """Фиксированная «сегодня» для демо: данные организаторов заканчиваются 23.11.2026."""
    d = os.getenv("DEMO_TODAY", "2026-11-24")
    return datetime.combine(date.fromisoformat(d), datetime.now().time().replace(microsecond=0))


def attrs_of(doc: dict) -> dict:
    return {a["enumName"]: a["value"] for a in doc["attributes"]}


def parse_ddmmyyyy(s: str | None) -> date | None:
    try:
        return datetime.strptime((s or "")[:10], "%d.%m.%Y").date()
    except ValueError:
        return None


class Bank:
    def __init__(self):
        self._lock = threading.RLock()
        self.reset()

    def reset(self):
        with self._lock:
            def load(n):
                return json.loads((DATA_DIR / f"{n}.json").read_text(encoding="utf-8"))
            self.clients = {c["id"]: c for c in load("clients")}
            self.balances = load("balances")
            self.counterparties = load("counterparties")
            self.links = load("client_counterparties")
            self.documents: list[dict] = load("documents")
            self._doc_seq = count(max(d["id"] for d in self.documents) + 1)
            self._num_seq = count(1)
            self.idem: dict[tuple, tuple] = {}
            self.otp: dict[int, dict] = {}
            self.otp_issued: dict[int, int] = {}
            self.faults: list[dict] = []
            ext = DATA_DIR.parent / "mock_ext" / "incoming.json"  # MOCK EXT: выручка, в наборе организаторов её нет
            self.incoming: list[dict] = json.loads(ext.read_text(encoding="utf-8")) if ext.exists() else []

    # ------------------------------------------------------------------ incoming (MOCK EXT)
    def list_incoming(self, cid: int, date_from: str | None, date_to: str | None) -> list[dict]:
        if cid not in self.clients:
            raise ApiError(404, f"Клиент с id {cid} не найден", "NOT_FOUND")
        rows = [r for r in self.incoming if r["clientId"] == cid
                and (not date_from or r["date"] >= date_from) and (not date_to or r["date"] <= date_to)]
        return sorted(rows, key=lambda r: (r["date"], r["id"]), reverse=True)

    # ------------------------------------------------------------------ faults (MOCK EXT)
    def add_fault(self, target: str, status: int, times: int = 1):
        with self._lock:
            self.faults.append({"target": target, "status": status, "left": times})

    def take_fault(self, target: str) -> int | None:
        with self._lock:
            for f in self.faults:
                if f["left"] > 0 and f["target"] in (target, "any"):
                    f["left"] -= 1
                    return f["status"]
            return None

    # ------------------------------------------------------------------ clients
    def client(self, cid: int) -> dict:
        c = self.clients.get(cid)
        if not c:
            raise ApiError(404, f"Клиент с id={cid} не найден")
        return c

    def list_clients(self) -> list[dict]:
        return [{"id": c["id"], "name": c["name"], "type": (c.get("type") or {}).get("nameShort"),
                 "accounts": len(c.get("accounts") or [])} for c in self.clients.values()]

    # ------------------------------------------------------------------ balance
    def owner_of(self, iban: str) -> int | None:
        return next((c["id"] for c in self.clients.values() if iban in (c.get("accounts") or [])), None)

    def _balance_row(self, iban: str) -> dict | None:
        owner = self.owner_of(iban)
        return next((b for b in self.balances if b["accountNumber"] == iban and b["clientId"] == owner), None)

    def balance(self, iban: str) -> dict:
        if not IBAN_RE.match(iban or ""):
            raise ApiError(400, f"Некорректный формат IBAN: {iban}", "INVALID_ACCOUNT_NUMBER")
        row = self._balance_row(iban)
        if row is None:
            raise ApiError(404, f"Счет {iban} не найден", "ACCOUNT_NOT_FOUND")
        return {"accountNumber": iban, "clientId": row["clientId"], "currency": {"code": "933", "alphaCode": "BYN"},
                "balance": row["balance"]}

    # ------------------------------------------------------------------ counterparties
    def counterparties_of(self, cid: int, unp: str | None = None, name: str | None = None) -> list[dict]:
        self.client(cid)
        ids = {link["counterparty_id"] for link in self.links if link["clientId"] == cid}
        res = [dict(c) for c in self.counterparties if c["counterparty_id"] in ids]
        if unp:
            res = [c for c in res if c["unp"] == unp]
        if name:
            res = [c for c in res if name.lower() in c["name"].lower()]
        return res

    # ------------------------------------------------------------------ documents
    @staticmethod
    def _public(d: dict) -> dict:
        out = {k: copy.deepcopy(v) for k, v in d.items() if k != "clientId"}
        return out

    def list_documents(self, cid: int, doc_type=None, status_id=None, date_from=None, date_to=None,
                       is_favorite=None, limit=20, offset=0) -> list[dict]:
        self.client(cid)
        if not (1 <= limit <= 100) or offset < 0:
            raise ApiError(400, "Некорректная пагинация: limit 1..100, offset ≥ 0")
        try:
            df = date.fromisoformat(date_from) if date_from else None
            dt = date.fromisoformat(date_to) if date_to else None
        except ValueError:
            raise ApiError(400, "Невалидные даты фильтрации (ожидается YYYY-MM-DD)")
        if df and dt and df > dt:
            raise ApiError(400, "Невалидные даты фильтрации: dateFrom больше dateTo")
        res = []
        for d in sorted(self.documents, key=lambda x: x["id"], reverse=True):
            if d["clientId"] != cid:
                continue
            if doc_type and d["docType"] != doc_type:
                continue
            if status_id is not None and d["status"]["id"] != status_id:
                continue
            if is_favorite is not None and bool(d.get("isFavorite")) != is_favorite:
                continue
            dd = parse_ddmmyyyy(attrs_of(d).get("COMMON_COLUMNS_DOC_DATE"))
            if (df and (not dd or dd < df)) or (dt and (not dd or dd > dt)):
                continue
            res.append(self._public(d))
        return res[offset:offset + limit]

    def _doc(self, cid: int, doc_id: int) -> dict:
        self.client(cid)
        d = next((x for x in self.documents if x["id"] == doc_id and x["clientId"] == cid), None)
        if not d:
            raise ApiError(404, f"Документ id={doc_id} не найден у клиента {cid}")
        return d

    def get_document(self, cid: int, doc_id: int) -> dict:
        return self._public(self._doc(cid, doc_id))

    def _idempotent(self, scope: str, key: str, body: dict, fn):
        k = (scope, key)
        fp = json.dumps(body, sort_keys=True, ensure_ascii=False)
        if k in self.idem:
            prev_fp, prev = self.idem[k]
            if prev_fp != fp:
                raise ApiError(409, "Повторный запрос с тем же X-Idempotency-Key, но с другими параметрами")
            return copy.deepcopy(prev)
        res = fn()
        self.idem[k] = (fp, copy.deepcopy(res))
        return res

    def create_document(self, cid: int, body: dict, idem_key: str) -> dict:
        with self._lock:
            c = self.client(cid)
            if body.get("docType") != "PAYDOCBY":
                raise ApiError(400, "Неверное значение docType (поддерживается PAYDOCBY)")
            if body.get("serviceType") not in ("MOBILE_CLIENT", "INTERNET_CLIENT"):
                raise ApiError(400, "Неверное значение serviceType")
            if not isinstance(body.get("customerCreatorId"), int):
                raise ApiError(400, "customerCreatorId обязателен (integer)")

            def make():
                now = demo_now()
                doc_id = next(self._doc_seq)
                doc = {
                    "clientId": cid, "id": doc_id, "docType": "PAYDOCBY",
                    "attributes": [
                        {"enumName": "PAYMENT_TYPE", "value": "1"},
                        {"enumName": "PAYMENT_URGENCY", "value": "21"},
                        {"enumName": "CHARGES_TYPE", "value": "1"},
                        {"enumName": "COMMON_COLUMNS_DOC_DATE", "value": now.strftime("%d.%m.%Y")},
                        {"enumName": "COMMON_COLUMNS_DOC_NUMBER", "value": f"{now:%Y%m}{next(self._num_seq):03d}"},
                        {"enumName": "COMMON_COLUMNS_CUSTOMER_UNP", "value": c.get("unp")},
                        {"enumName": "COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE", "value": "933"},
                        {"enumName": "COMMON_COLUMNS_CONTRAGENT_BANK_COUNTRY_CODE", "value": "112"},
                    ],
                    "status": {**STATUSES[DRAFT], "businessDescription": None},
                    "customerCreatorId": body["customerCreatorId"], "postClientCreatorId": None,
                    "serviceType": body["serviceType"], "isFavorite": False,
                }
                self._recompute_status(doc)
                self.documents.append(doc)
                return {"id": doc_id}

            return self._idempotent(f"create:{cid}", idem_key, body, make)

    @staticmethod
    def _recompute_status(doc: dict):
        a = attrs_of(doc)
        missing = [label for k, label in REQUIRED.items() if not (a.get(k) or "").strip()]
        if missing:
            doc["status"] = {**STATUSES[DRAFT], "businessDescription": "Не заполнены: " + ", ".join(missing)}
        else:
            doc["status"] = {**STATUSES[READY], "businessDescription": None}

    def _validate(self, cid: int, a: dict) -> list[str]:
        errs = []
        amt = a.get("COMMON_COLUMNS_AMOUNT")
        if amt not in (None, ""):
            try:
                v = Decimal(amt)
                if v <= 0:
                    errs.append("Сумма должна быть больше нуля")
                elif not re.fullmatch(r"\d+(\.\d{1,2})?", amt):
                    errs.append("Сумма: формат 0.00 (точка, не более 2 знаков после неё)")
            except InvalidOperation:
                errs.append("Сумма: не число")
        # Счёт списания — из учёта самого банка: проверяем принадлежность клиенту (контрольный ключ у части
        # синтетических счетов организаторов неверный, поэтому для собственных счетов его не проверяем).
        acc = a.get("COMMON_COLUMNS_CUSTOMER_ACCOUNT")
        if acc and acc not in (self.client(cid).get("accounts") or []):
            errs.append(f"Счёт списания {acc} не принадлежит клиенту")
        v = a.get("COMMON_COLUMNS_CONTRAGENT_ACCOUNT")
        if v not in (None, "") and (not IBAN_RE.match(v) or not is_valid_iban(v)):
            errs.append(f"Счёт получателя {v}: неверный формат или контрольный ключ IBAN")
        unp = a.get("COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER")
        if unp not in (None, "") and not re.fullmatch(r"\d{9}", unp):
            errs.append("УНП получателя: 9 цифр")
        bic = a.get("COMMON_COLUMNS_CONTRAGENT_BANK_BIC")
        if bic not in (None, "") and not re.fullmatch(r"[A-Z0-9]{8}([A-Z0-9]{3})?", bic):
            errs.append("БИК: 8 или 11 символов")
        dd = a.get("COMMON_COLUMNS_DOC_DATE")
        if dd not in (None, "") and not parse_ddmmyyyy(dd):
            errs.append("Дата документа: формат DD.MM.YYYY")
        purpose = a.get("PAYMENT_PURPOSE")
        if purpose and len(purpose) > 210:
            errs.append("Назначение платежа: не более 210 символов")
        return errs

    def patch_document(self, cid: int, doc_id: int, body: dict) -> dict:
        with self._lock:
            doc = self._doc(cid, doc_id)
            items = body.get("attributes")
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise ApiError(400, "attributes обязателен (массив объектов)")
            names = [i.get("enumName") for i in items]
            if len(names) != len(set(names)):
                raise ApiError(400, "Дублирование одинаковых enumName в одном запросе")
            ro = [n for n in names if n in READ_ONLY]
            if ro:
                raise ApiError(400, f"Попытка изменить системный read-only атрибут: {', '.join(ro)}")
            unknown = [str(n) for n in names if n not in EDITABLE]
            if unknown:
                raise ApiError(400, f"Неизвестный enumName: {', '.join(unknown)}")
            if doc["status"]["id"] not in (DRAFT, READY):
                s = doc["status"]
                raise ApiError(409, f"Редактирование запрещено: документ id={doc_id} находится в статусе "
                                    f"'{s['name']}' ({s['id']})")
            merged = attrs_of(doc)
            for i in items:
                v = i.get("value")
                merged[i["enumName"]] = None if v == "" else (None if v is None else str(v))
            errs = self._validate(cid, merged)
            if errs:
                raise ApiError(422, "; ".join(errs), extra={"errors": errs})
            order = [a["enumName"] for a in doc["attributes"]]
            order += [n for n in names if n not in order]
            doc["attributes"] = [{"enumName": n, "value": merged.get(n)} for n in order]
            if "isFavorite" in body:
                doc["isFavorite"] = bool(body["isFavorite"])
            self._recompute_status(doc)
            return self._public(doc)

    # ------------------------------------------------------------------ OTP (MOCK EXT)
    def issue_otp(self, cid: int, doc_id: int) -> dict:
        with self._lock:
            doc = self._doc(cid, doc_id)
            if doc["status"]["id"] != READY:
                raise ApiError(409, "Код можно запросить только для документа «Готов к подписанию» "
                                    f"(сейчас «{doc['status']['name']}»)")
            self.otp_issued[doc_id] = self.otp_issued.get(doc_id, 0) + 1
            if self.otp_issued[doc_id] > OTP_MAX_ISSUES:
                raise ApiError(409, "Слишком много запросов кода для этого документа — создайте платёж заново")
            code = f"{secrets.randbelow(1_000_000):06d}"
            self.otp[doc_id] = {"code": code, "expires": time.monotonic() + OTP_TTL_SEC, "left": OTP_ATTEMPTS}
            phone = (self.client(cid).get("contacts") or {}).get("chiefPhone") or ""
            masked = f"+{phone[:3]} ** ***-**-{phone[-2:]}" if len(phone) >= 5 else "номер не указан"
            amount = attrs_of(doc).get("COMMON_COLUMNS_AMOUNT")
            return {"documentId": doc_id, "sentTo": masked, "expiresIn": OTP_TTL_SEC, "attemptsLeft": OTP_ATTEMPTS,
                    # реальный банк отправил бы SMS; в симуляции текст SMS возвращается, чтобы UI его «показал»
                    "simulatedSms": f"Код {code} для подписи платежа на {amount} BYN. Никому его не сообщайте."}

    # ------------------------------------------------------------------ sign
    def sign(self, cid: int, doc_id: int, body: dict, idem_key: str) -> dict:
        with self._lock:
            doc = self._doc(cid, doc_id)
            sign_type = body.get("signType")
            if sign_type not in ("GOS_ECP", "OTP_SMS"):
                raise ApiError(400, "signType: GOS_ECP или OTP_SMS")
            if not isinstance(body.get("signerId"), int):
                raise ApiError(400, "signerId обязателен (integer)")
            try:
                raw = base64.b64decode(body.get("signature") or "", validate=True)
            except (binascii.Error, ValueError):
                raise ApiError(400, "Неверный формат Base64 в поле signature")
            if not raw:
                raise ApiError(400, "signature обязателен")

            def do_sign():
                if doc["status"]["id"] != READY:
                    raise ApiError(409, f"Документ в некорректном для подписания статусе «{doc['status']['name']}»")
                if sign_type == "OTP_SMS":
                    o = self.otp.get(doc_id)
                    if not o:
                        raise ApiError(422, "Код подтверждения не запрашивался или уже использован")
                    if time.monotonic() > o["expires"]:
                        self.otp.pop(doc_id, None)
                        raise ApiError(422, "Срок действия кода истёк, запросите новый")
                    if raw.decode(errors="ignore") != o["code"]:
                        o["left"] -= 1
                        if o["left"] <= 0:
                            self.otp.pop(doc_id, None)
                            raise ApiError(422, "Неверный код. Попытки исчерпаны, запросите новый код",
                                           extra={"attemptsLeft": 0})
                        raise ApiError(422, f"Неверный код подтверждения. Осталось попыток: {o['left']}",
                                       extra={"attemptsLeft": o["left"]})
                    self.otp.pop(doc_id, None)
                elif not body.get("certificateSerial"):
                    raise ApiError(422, "Для GOS_ECP обязателен certificateSerial")
                a = attrs_of(doc)
                amount = Decimal(a["COMMON_COLUMNS_AMOUNT"])
                row = self._balance_row(a["COMMON_COLUMNS_CUSTOMER_ACCOUNT"])
                if row is None:
                    raise ApiError(409, "Счёт списания не найден в АБС — подписание невозможно")
                if Decimal(row["balance"]) < amount:
                    raise ApiError(409, f"Недостаточно средств на счёте {row['accountNumber']}: "
                                        f"{row['balance']} BYN < {amount} BYN")
                row["balance"] = f"{Decimal(row['balance']) - amount:.2f}"
                now = demo_now()
                doc["attributes"].append({"enumName": "COMMON_COLUMNS_DATE_RECEIVED",
                                          "value": now.strftime("%d.%m.%Y %H:%M:%S")})
                doc["attributes"].append({"enumName": "COMMON_COLUMNS_DOC_REFERENCE", "value": f"IFT{doc_id:013d}"})
                doc["postClientCreatorId"] = body.get("postClientSignerId")
                doc["status"] = {**STATUSES[ACCEPTED], "businessDescription": None}
                return self._public(doc)

            return self._idempotent(f"sign:{cid}:{doc_id}", idem_key, body, do_sign)
