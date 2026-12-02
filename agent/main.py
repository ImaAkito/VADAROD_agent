"""Agent service: чат с агентом (SSE), подтверждение платежа (да → SMS-код → подпись), журнал аудита.

Запуск: uvicorn agent.main:app --port 8000
"""
import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from agent import config, confirm, netguard, taxes
from agent.audit import audit, current_client, current_session, current_turn
from agent.bank_client import BankAPIError, BankClient
from agent.llm import make_llm
from agent.loop import Sessions, run_turn
from agent.prompts import build_system_prompt
from agent.tools import today

MAX_MESSAGE = 2000
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
state: dict = {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    state["bank"] = BankClient()
    state["llm"] = make_llm()
    state["sessions"] = Sessions()
    state["prompts"] = {}
    yield
    await state["bank"].aclose()


app = FastAPI(title="Vadarod Agent", lifespan=lifespan)
netguard.install(app)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])


async def system_prompt(client_id: int) -> str:
    if client_id not in state["prompts"]:
        c = await state["bank"].client(client_id)
        state["prompts"][client_id] = build_system_prompt(c["name"], client_id, today().isoformat())
    return state["prompts"][client_id]


def bind(session):
    current_session.set(session.id)
    current_client.set(session.client_id)
    current_turn.set(None)


def voice_note(meta: dict | None) -> str:
    """Подсказка модели: запрос пришёл голосом — суммы и названия могли распознаться неверно."""
    m = meta or {}
    conf = m.get("confidence")
    pct = f"; уверенность распознавания {round(conf * 100)}%" if isinstance(conf, (int, float)) else ""
    return ("[Запрос продиктован голосом и проверен пользователем перед отправкой" + pct + ". Названия и суммы "
            "могли распознаться с ошибкой: если число неоднозначно или нет получателя/валюты — уточни; перед денежным "
            "действием явно повтори сумму и получателя.]\n")


def sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


class Attachment(BaseModel):
    name: str = Field("document", max_length=200)
    media_type: str = Field(..., max_length=100)
    data_base64: str = Field(..., max_length=11_500_000)  # 8 МБ файла в base64


class ChatIn(BaseModel):
    session_id: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    client_id: int | None = None
    message: str = ""
    attachment: Attachment | None = None
    input_mode: str = "text"            # text | voice
    voice: dict | None = None           # метаданные распознавания (уверенность, предупреждения)


@app.get("/api/health")
async def health():
    try:
        await state["bank"].list_clients()
        bank_ok = True
    except Exception:  # noqa: BLE001
        bank_ok = False
    model = config.LOCAL_MODEL if config.LLM_MODE == "local" else "mock"
    return {"ok": bank_ok, "bank": bank_ok, "llm_mode": config.LLM_MODE, "model": model,
            "today": today().isoformat(), "default_client_id": config.DEFAULT_CLIENT_ID}


@app.post("/api/voice")
async def voice(request: Request, session_id: str | None = None):
    """Аудио (webm/ogg/wav) → текст. Распознаётся локально, звук не сохраняется и никуда не отправляется.
    Текст НЕ выполняется: он возвращается в поле ввода, человек проверяет и отправляет сам."""
    from agent import voice as v
    if int(request.headers.get("content-length") or 0) > v.MAX_AUDIO_BYTES:
        raise HTTPException(413, "Запись слишком длинная.")
    audio = await request.body()
    if not audio:
        raise HTTPException(400, "Пустая запись")
    ctype = request.headers.get("content-type", "")
    suffix = ".ogg" if "ogg" in ctype else ".wav" if "wav" in ctype else ".mp4" if "mp4" in ctype else ".webm"
    try:
        res = await asyncio.to_thread(v.transcribe, audio, suffix)
    except Exception as e:  # noqa: BLE001
        logging.exception("voice failed")
        raise HTTPException(503, "Распознавание речи сейчас недоступно — введите запрос текстом.") from e
    if session_id:
        current_session.set(session_id)
    audit.record("voice_transcribed", session_id=session_id, chars=len(res["text"]), confidence=res["confidence"],
                 duration=res["duration"], reliable=res["reliable"], warnings=[w["code"] for w in res["warnings"]])
    return res


@app.get("/api/clients")
async def clients():
    return await state["bank"].list_clients()


@app.get("/api/accounts")
async def accounts(client_id: int = config.DEFAULT_CLIENT_ID):
    bank: BankClient = state["bank"]
    try:
        c = await bank.client(client_id)
    except BankAPIError as e:
        raise HTTPException(e.status or 503, e.message) from e
    out, total = [], 0.0
    for iban in c.get("accounts") or []:
        try:
            b = await bank.balance(iban)
            out.append({"iban": iban, "balance": float(b["balance"])})
            total += float(b["balance"])
        except BankAPIError as e:
            out.append({"iban": iban, "balance": None, "error": e.message})
    return {"client": {"id": c["id"], "name": c["name"], "unp": c.get("unp")}, "accounts": out, "total": total,
            "today": today().isoformat()}


class TaxProfileIn(BaseModel):
    client_id: int = config.DEFAULT_CLIENT_ID
    regime: str | None = None          # osn | single | unknown
    single_monthly: float | None = None
    quarter_income: float | None = None


class TaxPaidIn(BaseModel):
    client_id: int = config.DEFAULT_CLIENT_ID
    obligation_id: str


async def _tax_summary(client_id: int) -> dict:
    from agent.loop import Session as _S
    from agent.tools import ToolContext, _revenue_q
    acc = await accounts(client_id)
    rev = await _revenue_q(ToolContext(state["bank"], _S("tax", client_id=client_id)))
    return taxes.summary(client_id, today(), acc["total"], rev)


@app.get("/api/taxes")
async def get_taxes(client_id: int = config.DEFAULT_CLIENT_ID):
    return await _tax_summary(client_id)


@app.post("/api/taxes/profile")
async def set_tax_profile(body: TaxProfileIn):
    """Выбор режима с карточки (кнопкой). «Не знаю» → общая система по умолчанию, с пометкой «предположение»."""
    if body.regime not in ("osn", "single", "unknown"):
        raise HTTPException(422, "regime: osn | single | unknown")
    for v in (body.single_monthly, body.quarter_income):
        if v is not None and not 0 < v < 100_000_000:
            raise HTTPException(422, "Некорректная сумма")
    regime = "osn" if body.regime == "unknown" else body.regime
    changes = {"regime": regime, "assumed": body.regime == "unknown"}
    if body.single_monthly is not None:
        changes["single_monthly"] = body.single_monthly
    if body.quarter_income is not None:
        changes["quarter_income"] = body.quarter_income
    taxes.save_profile(body.client_id, **changes)
    current_client.set(body.client_id)
    audit.record("tax_profile_set", channel="ui_button", regime=regime, assumed=changes["assumed"])
    return await _tax_summary(body.client_id)


@app.post("/api/taxes/paid")
async def tax_paid(body: TaxPaidIn):
    known = [o["id"] for o in taxes.obligations(taxes.get_profile(body.client_id), today())]
    if body.obligation_id not in known:
        raise HTTPException(404, "Нет такого налога")
    taxes.mark_paid(body.client_id, body.obligation_id)
    current_client.set(body.client_id)
    audit.record("tax_marked_paid", channel="ui_button", obligation_id=body.obligation_id)
    return await _tax_summary(body.client_id)


@app.get("/api/summary")
async def summary(client_id: int = config.DEFAULT_CLIENT_ID):
    """Утренняя сводка при открытии чата — отдельным запросом, чтобы не мешать ходу диалога."""
    from agent.loop import Session as _S
    from agent.tools import ToolContext, ToolError, daily_summary
    current_client.set(client_id)
    try:
        res, _, _ = await daily_summary(ToolContext(state["bank"], _S("summary", client_id=client_id)), {})
    except ToolError as e:
        raise HTTPException(503, e.message) from e
    return res


class PlanIn(BaseModel):
    client_id: int = config.DEFAULT_CLIENT_ID


@app.delete("/api/plans/{plan_id}")
async def delete_plan(plan_id: str, client_id: int = config.DEFAULT_CLIENT_ID):
    from agent import plans
    if not plans.remove(client_id, plan_id):
        raise HTTPException(404, "Нет такого планового события")
    return {"items": plans.list_plans(client_id)}


@app.post("/api/chat")
async def chat(body: ChatIn):
    if not body.message.strip() and not body.attachment:
        raise HTTPException(400, "Пустое сообщение — напишите или скажите, что нужно сделать.")
    if len(body.message) > MAX_MESSAGE:
        raise HTTPException(400, f"Сообщение слишком длинное ({len(body.message)} символов, максимум {MAX_MESSAGE}). "
                                 "Сократите его или разбейте на несколько запросов.")
    session = state["sessions"].get(body.session_id, body.client_id)
    try:
        system = await system_prompt(session.client_id)
    except BankAPIError as e:
        raise HTTPException(503, f"Банковский сервис недоступен: {e.message}") from e

    async def stream():
        yield sse({"type": "session", "session_id": session.id, "client_id": session.client_id})
        if session.lock.locked():
            yield sse({"type": "error", "message": "Агент ещё отвечает на предыдущий запрос."})
            yield sse({"type": "done"})
            return
        async with session.lock:
            text = body.message
            if body.input_mode == "voice":
                text = voice_note(body.voice) + text
            try:
                async for ev in run_turn(session, state["llm"], state["bank"], system, text,
                                         body.attachment.model_dump() if body.attachment else None,
                                         channel="voice" if body.input_mode == "voice" else "chat"):
                    yield sse(ev)
            except asyncio.CancelledError:
                # «Остановить» или закрытая вкладка: дальше ничего не делаем, фиксируем в журнале
                session.repair()
                audit.record("turn_cancelled", session_id=session.id, client_id=session.client_id)
                raise
            except ValueError as e:
                yield sse({"type": "error", "message": str(e)})
            except Exception:  # noqa: BLE001
                logging.exception("turn failed")
                audit.record("error", where="turn", message="unhandled")
                yield sse({"type": "error", "message": "Внутренняя ошибка агента. Повторите запрос."})
        yield sse({"type": "done", "turn_id": current_turn.get()})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _session_for_doc(session_id: str | None, doc_id: int):
    if not session_id:
        raise HTTPException(400, "session_id обязателен")
    s = state["sessions"].get(session_id)
    bind(s)
    pending = (s.pending_draft or {}).get("document_id") or (s.otp or {}).get("document_id")
    if pending != doc_id:
        raise HTTPException(409, f"Черновик № {doc_id} не ожидает подтверждения в этой сессии")
    return s


@app.post("/api/payments/{doc_id}/confirm")
async def confirm_payment(doc_id: int, session_id: str | None = None):
    """Явное «да» кнопкой → банк выдаёт SMS-код. Платёж ещё НЕ отправлен."""
    s = _session_for_doc(session_id, doc_id)
    async with s.lock:
        return {"events": await confirm.start(s, state["bank"], channel="button")}


class CodeIn(BaseModel):
    session_id: str
    code: str = Field(..., pattern=r"^\d{6}$")


@app.post("/api/payments/{doc_id}/code")
async def submit_code(doc_id: int, body: CodeIn):
    """Ввод SMS-кода → POST /sign (OTP_SMS). Единственный путь отправки платежа."""
    s = _session_for_doc(body.session_id, doc_id)
    async with s.lock:
        return {"events": await confirm.submit_code(s, state["bank"], body.code, channel="sms_popup")}


@app.post("/api/payments/{doc_id}/decline")
async def decline_payment(doc_id: int, session_id: str | None = None):
    s = _session_for_doc(session_id, doc_id)
    async with s.lock:
        return {"events": await confirm.decline(s, channel="button")}


@app.get("/api/audit")
async def audit_log(session_id: str, turn_id: str | None = None):
    return {"session_id": session_id, "events": audit.session(session_id, turn_id)}


class FaultIn(BaseModel):
    target: str = "documents"
    status: int = 500
    times: int = 1


@app.post("/api/faults")
async def add_fault(f: FaultIn):
    """Демо: следующий вызов банка `target` вернёт ошибку (500/502/504)."""
    return await state["bank"].admin("POST", "/admin/faults", f.model_dump())


@app.delete("/api/faults")
async def clear_faults():
    return await state["bank"].admin("DELETE", "/admin/faults")


@app.post("/api/reset")
async def reset():
    await state["bank"].admin("POST", "/admin/reset")
    state["sessions"].clear()
    audit.clear()
    taxes.reset()
    from agent import plans
    plans.reset()
    return {"ok": True}


# --- Собранный фронт (web/dist) раздаётся самим агентом: для запуска не нужен Node.js.
#     Монтируется последним, чтобы не перекрывать /api/*.
from pathlib import Path as _Path  # noqa: E402

from fastapi.staticfiles import StaticFiles  # noqa: E402

_DIST = _Path(__file__).resolve().parent.parent / "web" / "dist"
@app.middleware("http")
async def _no_cache_index(request: Request, call_next):
    """index.html не кэшируем: после пересборки фронта браузер сразу берёт новые assets (у них хэш в имени)."""
    response = await call_next(request)
    p = request.url.path
    if not p.startswith(("/api", "/assets")):
        response.headers["Cache-Control"] = "no-cache"
    return response


if _DIST.exists():
    app.mount("/", StaticFiles(directory=_DIST, html=True), name="web")
