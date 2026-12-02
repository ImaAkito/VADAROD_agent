"""Цикл агента-оркестратора: модель решает, что вызвать → код выполняет → результат обратно модели.

Подтверждение платежа («да»/«нет»/SMS-код) перехватывается ДО модели и обрабатывается кодом (agent/confirm.py).
Все шаги пишутся в журнал аудита (agent/audit.py). События уходят во фронт через SSE (docs/API_CONTRACT.md).
"""
import base64
import logging
import re
import time
import uuid
from dataclasses import dataclass, field

from agent import config, confirm, documents, guards, taxes
from agent.llm import LLMUnavailable
from agent.audit import audit, current_client, current_session, current_turn
from agent.bank_client import BankClient
from agent.tools import TOOL_DEFS, TOOL_TITLES, ToolError, run_tool, to_tool_content

log = logging.getLogger("agent")

DOC_TYPES = {"application/pdf"}
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
INCOMING_RX = re.compile(r"кто\s+(мне\s+)?(за)?плати|поступлени|пришл\w*\s+(ли\s+)?(деньги|оплат|платеж)|"
                         r"выручк|входящ\w+\s+платеж|заплатил\w*\s+ли", re.IGNORECASE)
BALANCE_RX = re.compile(r"баланс|остат(ок|ки|ка)|сколько\s+(у\s+меня\s+)?денег|что\s+на\s+сч[её]т", re.IGNORECASE)
FORECAST_RX = re.compile(r"хват\w*\s+(ли\s+)?(мне\s+)?денег|прогноз|кэш\s*-?флоу|cash\s*flow|денежн\w+\s+пот|"
                         r"до\s+конца\s+(месяца|года)|на\s+месяц\s+вперёд", re.IGNORECASE)


@dataclass
class Session:
    id: str
    client_id: int = config.DEFAULT_CLIENT_ID
    messages: list = field(default_factory=list)
    pending_results: list | None = None  # отложенные tool_result, пока модель ждёт ответа на ask_user
    pending_ask_id: str | None = None
    pending_draft: dict | None = None    # черновик, ожидающий явного «да»
    otp: dict | None = None              # выдан SMS-код, ждём ввода
    ui_events: list = field(default_factory=list)
    uploads: dict = field(default_factory=dict)
    known: set = field(default_factory=set)
    last_document: dict | None = None       # числа из ответов банка и из слов пользователя (факты)   # sha256 загруженных файлов → когда/как назывался (дубли)
    lock: object = None
    tax_drafts: dict = field(default_factory=dict)  # черновик № → id налога (отметить уплаченным после подписи)
    tax_shown: bool = False             # налоговое напоминание показывается раз за сессию

    def set_pending(self, draft: dict):
        self.pending_draft = {k: draft[k] for k in ("document_id", "amount", "counterparty", "counterparty_account",
                                                    "from_account", "purpose")}
        self.otp = None

    def clear_pending(self):
        self.pending_draft = None

    def repair(self, reason: str = "Запрос отменён пользователем — шаг не выполнен."):
        """После отмены/обрыва история может заканчиваться вызовом инструмента без результата — закрываем его,
        чтобы следующий ход модели был корректным."""
        if not self.messages or self.messages[-1]["role"] != "assistant":
            return
        content = self.messages[-1]["content"]
        if not isinstance(content, list):
            return
        uses = []
        for b in content:
            t = b.get("type") if isinstance(b, dict) else getattr(b, "type", None)
            if t == "tool_use":
                uses.append(b["id"] if isinstance(b, dict) else b.id)
        if uses:
            self.messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": u, "content": reason, "is_error": True} for u in uses]})
        self.pending_results = self.pending_ask_id = None


class Sessions:
    def __init__(self):
        self._s: dict[str, Session] = {}

    def get(self, sid: str | None, client_id: int | None = None) -> Session:
        import asyncio
        sid = sid or uuid.uuid4().hex[:12]
        s = self._s.get(sid)
        if s is None or (client_id and s.client_id != client_id):
            s = Session(id=sid, client_id=client_id or config.DEFAULT_CLIENT_ID, lock=asyncio.Lock())
            self._s[sid] = s
        return s

    def clear(self):
        self._s.clear()


def build_user_content(text: str, attachment: dict | None) -> list[dict]:
    """Сообщение пользователя для модели — только текст: PDF и фото к этому моменту уже разобраны кодом."""
    if attachment:
        raise ValueError("Поддерживаются PDF, PNG, JPEG, WEBP")
    return [{"type": "text", "text": text or "Подготовь платёж по приложенному документу."}]


def _ev(type_: str, **kw) -> dict:
    return {"type": type_, **kw}


def _final_texts(events: list[dict]) -> str:
    return "\n".join(e.get("text") or e.get("message") or "" for e in events if e["type"] in ("final", "error",
                                                                                               "otp_error"))


async def run_turn(session: Session, llm, bank: BankClient, system: str, text: str,
                   attachment: dict | None = None, channel: str = "chat"):
    """Асинхронный генератор событий одного хода пользователя."""
    turn_id = uuid.uuid4().hex[:10]
    current_session.set(session.id)
    current_turn.set(turn_id)
    current_client.set(session.client_id)
    # SMS-код, набранный в чате, в журнал не пишем (как и при вводе в окне)
    is_code = bool((session.otp or session.pending_draft) and confirm.CODE_RE.match(text or ""))
    audit.record("turn_started", channel=channel, attachment=bool(attachment),
                 user_text="[SMS-код скрыт]" if is_code else (text or "")[:300])
    if session.pending_results is None:
        session.repair()
    t_start = time.monotonic()

    # --- 1. подтверждение / отказ / SMS-код — обрабатывает код, не модель
    kind = None if attachment else confirm.classify(session, text)
    if kind:
        if kind == "yes":
            events = await confirm.start(session, bank, channel="chat_text", user_text=text)
        elif kind == "no":
            events = await confirm.decline(session, channel="chat_text", user_text=text)
        else:
            events = await confirm.submit_code(session, bank, confirm.CODE_RE.match(text).group(1), channel="chat_text")
            text = "[введён SMS-код]"  # код не сохраняем в истории диалога
        for ev in events:
            yield ev
        # чтобы модель знала контекст в следующих ходах
        session.messages.append({"role": "user", "content": [{"type": "text", "text": text}]})
        session.messages.append({"role": "assistant", "content": [{"type": "text", "text": _final_texts(events) or "ok"}]})
        audit.record("turn_finished", outcome=f"confirmation:{kind}", ms=round((time.monotonic() - t_start) * 1000))
        return

    # --- 2. предохранитель: заведомо некорректные денежные команды отсекает код (одинаково для текста и голоса)
    plain = re.sub(r"^\[[^\]]*\]\s*", "", text or "")
    guards.collect_numbers(plain, session.known)  # суммы, названные пользователем, — тоже «известные»
    from agent.voice import words_to_numbers
    guards.collect_numbers([float(n) for n in words_to_numbers(plain)], session.known)  # «двадцать пять» → 25
    g = None if attachment else guards.precheck(plain)
    if g:
        yield _ev("final", text=g["reply"])
        session.messages.append({"role": "user", "content": [{"type": "text", "text": plain}]})
        session.messages.append({"role": "assistant", "content": [{"type": "text", "text": g["reply"]}]})
        audit.record("turn_finished", outcome=f"guard:{g['code']}", ms=round((time.monotonic() - t_start) * 1000))
        return

    # --- 3. обычный ход: модель + инструменты
    # налоги: раз за сессию — выбор режима (если не выбран) или напоминание о ближайших сроках. Ход не блокирует.
    if not session.tax_shown:
        session.tax_shown = True
        prof = taxes.get_profile(session.client_id)
        if not prof or not prof.get("regime"):
            yield _ev("card", kind="tax_onboarding", data={"client_id": session.client_id})

    notes = []
    if session.ui_events:
        notes.append("События интерфейса: " + "; ".join(session.ui_events))
        session.ui_events = []
    if session.pending_draft:
        d = session.pending_draft
        notes.append(f"Черновик № {d['document_id']} на {d['amount']} BYN ({d['counterparty']}) ждёт явного «да» "
                     "пользователя; без него платёж не отправляется.")
    # маленькая модель среди многих инструментов путает «хватит ли денег» с налогами и отвечает без данных —
    # подсказываем нужный инструмент (решение всё равно за моделью, цифры — только из инструмента)
    if FORECAST_RX.search(text or "") and not attachment:
        notes.append("Для ответа нужен инструмент forecast (прогноз остатка).")
    elif INCOMING_RX.search(text or "") and not attachment:
        notes.append("Для ответа нужен инструмент search_incoming (входящие платежи).")
    elif BALANCE_RX.search(text or "") and not attachment:
        notes.append("Для ответа нужен инструмент get_accounts — без него остаток неизвестен.")
    corrected, fixes = guards.fix_typos(text or "")
    if fixes:
        text = corrected
        notes.append("Исправлены опечатки: " + ", ".join(fixes))
    if session.otp:
        notes.append(f"Пользователю отправлен SMS-код для черновика № {session.otp['document_id']}; ждём ввода кода.")
    full_text = (f"[{' '.join(notes)}]\n" if notes else "") + (text or "")
    if attachment:
        mt = attachment.get("media_type", "")
        if len(attachment.get("data_base64") or "") * 3 // 4 > MAX_ATTACHMENT_BYTES:
            raise ValueError("Файл больше 8 МБ — пришлите файл меньше или реквизиты текстом.")
        from agent import ocr
        if mt == "application/pdf" or (mt in IMAGE_TYPES and ocr.available()):
            r = documents.analyze(attachment.get("name") or "document", documents.decode(attachment),
                                  session.uploads, kind="pdf" if mt == "application/pdf" else "image")
            audit.record("document_received", name=r["name"], pages=r["pages"], sha=r["sha"], ok=r["ok"],
                         checks=[x["code"] for x in r["checks"]])
            session.last_document = r
            guards.collect_numbers({"fields": r["fields"], "invoices": r.get("invoices")}, session.known)
            yield _ev("card", kind="document", data={k: r[k] for k in ("name", "pages", "checks", "fields", "ok")})
            full_text = (full_text or "Подготовь платёж по приложенному счёту.") + "\n\n" + documents.to_model_text(r)
            attachment = None
        elif mt in IMAGE_TYPES:
            msg = ("Распознавание фото (OCR) на этом компьютере не установлено. Пришлите счёт в PDF с текстом или "
                   "напишите реквизиты сообщением: получатель, УНП, счёт, сумма, назначение.")
            audit.record("document_received", name=attachment.get("name"), ok=False, checks=["IMAGE_NOT_SUPPORTED"])
            yield _ev("final", text=msg)
            audit.record("turn_finished", outcome="image_not_supported")
            return
    user_blocks = build_user_content(full_text, attachment)

    if session.pending_results is not None:  # ответ на ask_user
        results = [{**r, "content": f"Пользователь ответил: {text}"} if r["tool_use_id"] == session.pending_ask_id
                   else r for r in session.pending_results]
        session.messages.append({"role": "user", "content": results + user_blocks})
        session.pending_results = session.pending_ask_id = None
    else:
        session.messages.append({"role": "user", "content": user_blocks})

    grounding_retries = 0
    turn_summaries: list[str] = []  # итоги инструментов этого хода — их считает код, им можно верить
    for step in range(config.MAX_STEPS):
        t0 = time.monotonic()
        try:
            resp = await llm.create(system, session.messages, TOOL_DEFS)
        except LLMUnavailable as e:
            log.warning("local LLM: %s", e)
            audit.record("error", where="llm", message=str(e)[:200])
            yield _ev("error", message="Модель сейчас недоступна, запрос не выполнен. Повторите через минуту — "
                                       "данные и черновики не потеряны.")
            return
        usage = getattr(resp, "usage", None)
        audit.record("llm_call", step=step, stop_reason=resp.stop_reason, ms=round((time.monotonic() - t0) * 1000),
                     input_tokens=getattr(usage, "input_tokens", None), output_tokens=getattr(usage, "output_tokens", None))
        session.messages.append({"role": "assistant", "content": resp.content})

        if resp.stop_reason == "refusal":
            yield _ev("final", text="С этим запросом я помочь не могу. Спросите про счета, платежи или прогноз.")
            audit.record("turn_finished", outcome="refusal", steps=step + 1)
            return

        tool_uses = [b for b in resp.content if b.type == "tool_use"]
        texts = [b.text for b in resp.content if b.type == "text" and b.text.strip()]
        if not tool_uses:
            answer = "\n\n".join(texts) or "Готово."
            reason = guards.ungrounded(answer, session.known, bool(session.pending_draft or getattr(session, "last_draft_id", None)))
            if reason:
                audit.record("error", where="grounding", message=reason, retry=grounding_retries == 0)
                if grounding_retries == 0:
                    grounding_retries += 1
                    session.messages.append({"role": "user", "content": [{"type": "text", "text": (
                        f"[Служебно, пользователю это не показывать и не упоминать: предыдущий ответ отклонён — {reason}. "
                        "Ответь заново на исходный вопрос пользователя. Цифры бери только из инструментов: остаток — "
                        "get_accounts, платежи — search_payments, прогноз — forecast. Не пиши «черновик подготовлен», "
                        "если не вызывал prepare_payment/repeat_last_payment.]")}]})
                    continue
                # модель дважды назвала цифры не из данных — вместо её текста показываем итог, посчитанный кодом
                if not turn_summaries and FORECAST_RX.search(plain):
                    # вопрос про прогноз, а модель так и не вызвала forecast — считаем прогноз кодом сами
                    audit.record("tool_call", tool="forecast", args={"horizon": "end_of_month"}, by="code_fallback")
                    try:
                        result, summary, card = await run_tool(bank, session, "forecast", {"horizon": "end_of_month"})
                        guards.collect_numbers(result, session.known)
                        audit.record("tool_result", tool="forecast", ok=True, summary=summary, by="code_fallback")
                        turn_summaries.append(summary)
                        if card:
                            yield _ev("card", **card)
                    except ToolError as e:
                        turn_summaries.append(e.message)
                answer = (("Коротко по данным банка (посчитано кодом, подробности — в карточках выше):\n"
                           + "\n".join(f"• {s}" for s in turn_summaries)) if turn_summaries else
                          "Не смог ответить по данным банка. Уточните, что нужно: остаток, платежи, прогноз или налоги.")
            if resp.stop_reason == "max_tokens":
                answer += "\n…(ответ обрезан)"
            yield _ev("final", text=answer)
            audit.record("turn_finished", outcome="answer", steps=step + 1,
                         ms=round((time.monotonic() - t_start) * 1000))
            return
        for t in texts:
            yield _ev("step", text=t)

        results, ask = [], None
        for tu in tool_uses:
            args = dict(tu.input or {})
            if tu.name == "ask_user":
                ask = tu
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": "Ожидаю ответа пользователя"})
                continue
            audit.record("tool_call", tool=tu.name, args=args, tool_use_id=tu.id)
            yield _ev("tool_call", id=tu.id, name=tu.name, title=TOOL_TITLES.get(tu.name, tu.name), args=args)
            try:
                result, summary, card = await run_tool(bank, session, tu.name, args)
                guards.collect_numbers(result, session.known)
                if summary and tu.name != "get_audit_trail":
                    turn_summaries.append(summary)
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": to_tool_content(result)})
                audit.record("tool_result", tool=tu.name, ok=True, summary=summary, tool_use_id=tu.id)
                yield _ev("tool_result", id=tu.id, ok=True, summary=summary)
                if card:
                    yield _ev("card", **card)
            except ToolError as e:
                results.append({"type": "tool_result", "tool_use_id": tu.id,
                                "content": to_tool_content(e.as_result()), "is_error": True})
                audit.record("tool_result", tool=tu.name, ok=False, summary=e.message, tool_use_id=tu.id,
                             http_status=e.api.status if e.api else None)
                yield _ev("tool_result", id=tu.id, ok=False, summary=e.message)
            except Exception as e:  # noqa: BLE001 — модель должна получить ответ на каждый tool_use
                log.exception("tool crashed")
                results.append({"type": "tool_result", "tool_use_id": tu.id, "is_error": True,
                                "content": "Внутренняя ошибка инструмента. Сообщи пользователю и предложи повторить."})
                audit.record("tool_result", tool=tu.name, ok=False, summary=f"crash: {type(e).__name__}",
                             tool_use_id=tu.id)
                yield _ev("tool_result", id=tu.id, ok=False, summary="Внутренняя ошибка")

        if ask:
            q = ask.input or {}
            session.pending_results, session.pending_ask_id = results, ask.id
            audit.record("clarification_asked", question=q.get("question"), options=q.get("options") or [])
            yield _ev("clarify", question=q.get("question", "Уточните, пожалуйста"), options=q.get("options") or [])
            audit.record("turn_finished", outcome="clarify", steps=step + 1)
            return
        session.messages.append({"role": "user", "content": results})

    audit.record("turn_finished", outcome="max_steps", steps=config.MAX_STEPS)
    yield _ev("final", text="Не удалось завершить за отведённое число шагов. Уточните запрос, пожалуйста.")
