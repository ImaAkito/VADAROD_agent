"""Mock Bank API по спецификации Vadarod (Хакатон.rar → «Спецификация API (mock)»).

Запуск: uvicorn bank.main:app --port 8001   (Swagger: http://localhost:8001/docs)
Все /api/v1/* требуют заголовки Authorization и X-Request-ID (UUID), как в спецификации.
"""
import uuid
from datetime import datetime, timezone

from fastapi import Body, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from agent import netguard
from bank.store import ApiError, Bank

app = FastAPI(title="Mock Bank API (Vadarod spec)", version="1.0.0",
              description="Имитация банковских эндпоинтов по спецификации организаторов хакатона. "
                          "Расширения mock помечены тегом «mock-ext».")
bank = Bank()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


netguard.install(app)


@app.exception_handler(ApiError)
async def api_error(request: Request, exc: ApiError):
    path = request.url.path
    if path.endswith("/balance"):  # формат ошибок из спецификации «API Баланс»
        body = {"timestamp": _now(), "requestId": request.headers.get("x-request-id"),
                "error": {"code": exc.code or ApiError.REASONS.get(exc.status, "ERROR").upper().replace(" ", "_"),
                          "message": exc.message}}
    else:
        body = {"timestamp": _now(), "status": exc.status, "error": ApiError.REASONS.get(exc.status, "Error"),
                "message": exc.message, "path": path}
    body.update(exc.extra)
    return JSONResponse(status_code=exc.status, content=body,
                        headers={"X-Request-ID": request.headers.get("x-request-id", "")})


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return await api_error(request, ApiError(400, "Некорректный формат параметров запроса"))


def guard(request: Request, target: str, idempotency: bool = False):
    """Заголовки по спецификации + инъекция сбоев (mock-ext)."""
    auth = request.headers.get("authorization", "")
    if not auth.strip():
        raise ApiError(401, "Отсутствует, невалиден или истек токен авторизации", "UNAUTHORIZED")
    rid = request.headers.get("x-request-id")
    try:
        uuid.UUID(rid or "")
    except ValueError:
        raise ApiError(400, "Отсутствует или некорректен заголовок X-Request-ID (UUID)", "BAD_REQUEST")
    if idempotency:
        try:
            uuid.UUID(request.headers.get("x-idempotency-key") or "")
        except ValueError:
            raise ApiError(400, "Отсутствует или некорректен заголовок X-Idempotency-Key (UUID)")
    fault = bank.take_fault(target)
    if fault:
        msgs = {500: "Внутренняя ошибка сервиса или таймаут при обращении к смежным банковским системам",
                502: "АБС недоступна или вернула некорректный ответ",
                504: "Превышено время ожидания ответа от АБС"}
        raise ApiError(fault, msgs.get(fault, "Сбой сервиса"),
                       {502: "ABS_UNAVAILABLE", 504: "ABS_TIMEOUT"}.get(fault, "INTERNAL_ERROR"))


def parse_id(raw: str, what: str = "id клиента") -> int:
    if not raw.isdigit():
        raise ApiError(400, f"Нарушен формат параметра: {what} должен быть числом")
    return int(raw)


# ----------------------------------------------------------------------------- spec endpoints
@app.get("/api/v1/clients/{id}", tags=["Клиенты"])
def get_client(id: str, request: Request):
    guard(request, "clients")
    return bank.client(parse_id(id))


@app.get("/api/v1/accounts/{accountNumber}/balance", tags=["Баланс"])
def get_balance(accountNumber: str, request: Request):
    guard(request, "balance")
    return bank.balance(accountNumber)


@app.get("/api/v1/clients/{id}/counterparties", tags=["Контрагенты"])
def get_counterparties(id: str, request: Request, unp: str | None = None, name: str | None = None):
    guard(request, "counterparties")
    return bank.counterparties_of(parse_id(id), unp, name)


@app.get("/api/v1/clients/{id}/documents", tags=["Документы"])
def get_documents(id: str, request: Request, docType: str | None = None, statusId: int | None = None,
                  dateFrom: str | None = None, dateTo: str | None = None, isFavorite: bool | None = None,
                  limit: int = Query(20), offset: int = Query(0)):
    guard(request, "documents")
    return bank.list_documents(parse_id(id), docType, statusId, dateFrom, dateTo, isFavorite, limit, offset)


@app.get("/api/v1/clients/{id}/documents/{documentId}", tags=["Документы"])
def get_document(id: str, documentId: str, request: Request):
    guard(request, "documents")
    return bank.get_document(parse_id(id), parse_id(documentId, "documentId"))


class CreateDoc(BaseModel):
    docType: str | None = None
    serviceType: str | None = None
    customerCreatorId: int | None = None


@app.post("/api/v1/clients/{id}/documents", status_code=201, tags=["Создание документов"])
def create_document(id: str, request: Request, body: CreateDoc):
    guard(request, "create", idempotency=True)
    cid = parse_id(id)
    res = bank.create_document(cid, body.model_dump(), request.headers["x-idempotency-key"])
    return JSONResponse(status_code=201, content=res,
                        headers={"Location": f"/api/v1/clients/{cid}/documents/{res['id']}",
                                 "X-Request-ID": request.headers["x-request-id"]})


@app.patch("/api/v1/clients/{id}/documents/{documentId}", tags=["Создание документов"])
def patch_document(id: str, documentId: str, request: Request, body: dict = Body(...)):
    guard(request, "patch")
    return bank.patch_document(parse_id(id), parse_id(documentId, "documentId"), body)


@app.post("/api/v1/clients/{id}/documents/{documentId}/sign", tags=["Создание документов"])
def sign_document(id: str, documentId: str, request: Request, body: dict = Body(...)):
    guard(request, "sign", idempotency=True)
    return bank.sign(parse_id(id), parse_id(documentId, "documentId"), body, request.headers["x-idempotency-key"])


# ----------------------------------------------------------------------------- mock extensions
@app.post("/api/v1/clients/{id}/documents/{documentId}/otp", tags=["mock-ext"])
def request_otp(id: str, documentId: str, request: Request):
    """MOCK EXT: выдать одноразовый SMS-код для подписи OTP_SMS (в реальном банке код уходит на телефон)."""
    guard(request, "otp")
    return bank.issue_otp(parse_id(id), parse_id(documentId, "documentId"))


@app.get("/api/v1/clients/{id}/incoming", tags=["mock-ext"])
def get_incoming(id: str, request: Request, dateFrom: str | None = None, dateTo: str | None = None):
    """MOCK EXT: входящие платежи (выручка) — как строки банковской выписки. В спецификации организаторов
    поступлений нет; без них прогноз и налог на ОСН считаются только по расходам и словам пользователя."""
    guard(request, "incoming")
    return bank.list_incoming(parse_id(id), dateFrom, dateTo)


@app.get("/api/v1/clients", tags=["mock-ext"])
def list_clients(request: Request):
    """MOCK EXT: список синтетических клиентов для выбора профиля в демо."""
    guard(request, "clients")
    return bank.list_clients()


class Fault(BaseModel):
    target: str = "any"  # clients | balance | counterparties | documents | create | patch | otp | sign | any
    status: int = 500
    times: int = 1


@app.post("/admin/faults", tags=["mock-ext"])
def add_fault(f: Fault):
    """MOCK EXT: следующие `times` вызовов `target` вернут ошибку `status` (500/502/504) — для демо обработки сбоев."""
    bank.add_fault(f.target, f.status, f.times)
    return {"ok": True, "faults": bank.faults}


@app.delete("/admin/faults", tags=["mock-ext"])
def clear_faults():
    bank.faults.clear()
    return {"ok": True}


@app.post("/admin/reset", tags=["mock-ext"])
def reset():
    bank.reset()
    return {"ok": True}


@app.get("/health")
def health():
    from bank.store import demo_now
    return {"ok": True, "today": demo_now().date().isoformat()}
