"""Подтверждение и отправка платежа — ТОЛЬКО код, без участия модели.

Цепочка: черновик «Готов к подписанию» → явное «да» (текстом или кнопкой) → банк выдаёт одноразовый SMS-код
→ человек вводит код → POST /sign (signType=OTP_SMS). На «нет» или молчание ничего не отправляется.
Каждый шаг фиксируется в журнале аудита.
"""
import re
import uuid

from agent.audit import audit
from agent.bank_client import BankAPIError, BankClient
from agent.tools import flatten, money

YES_RE = re.compile(r"^\s*(да|ага|подтверждаю|подтвердить|отправляй|отправь|отправить|давай|ок|окей|согласен|yes)"
                    r"([\s,.!]+(да|отправляй|отправь|подтверждаю|платёж|платеж))*[\s.!)]*$", re.IGNORECASE)
NO_RE = re.compile(r"^\s*(нет|не надо|не отправляй|не нужно|отмена|отменить|отмени|отклонить|отклоняю|стоп|no)"
                   r"[\s,.!]*$", re.IGNORECASE)
CODE_RE = re.compile(r"^\s*(\d{6})\s*$")


def classify(session, text: str) -> str | None:
    """Решение принимает код по точным шаблонам: модель не может «додумать» согласие."""
    if session.otp and CODE_RE.match(text or ""):
        return "code"
    if session.pending_draft and YES_RE.match(text or ""):
        return "yes"
    if session.pending_draft and NO_RE.match(text or ""):
        return "no"
    return None


async def start(session, bank: BankClient, channel: str, user_text: str | None = None) -> list[dict]:
    d = session.pending_draft
    if not d:
        return [{"type": "error", "message": "Нет черновика, ожидающего подтверждения."}]
    try:
        doc = flatten(await bank.document(session.client_id, d["document_id"]))
    except BankAPIError as e:
        return [{"type": "error", "message": f"Не удалось проверить черновик перед отправкой ({e.status}). "
                                              "Платёж НЕ отправлен. Повторите подтверждение через минуту."}]
    if doc["status_id"] != 17010:
        session.clear_pending()
        return [{"type": "error", "message": f"Черновик № {doc['document_id']} в статусе «{doc['status']}» — "
                                              "подтвердить его нельзя. Платёж НЕ отправлен."}]
    changed = [k for k in ("amount", "counterparty_account", "from_account")
               if str(doc.get(k)) != str(d.get(k)) and not (k == "amount" and float(doc[k] or 0) == float(d[k] or 0))]
    if changed:  # черновик в банке изменился после того, как человек увидел карточку — не подписываем
        session.clear_pending()
        audit.record("payment_sign_failed", document_id=doc["document_id"], stage="recheck",
                     message="черновик изменён после показа: " + ", ".join(changed))
        return [{"type": "error", "message": f"Черновик № {doc['document_id']} изменился после того, как вы его "
                                              "видели. Платёж НЕ отправлен — подготовьте его заново."}]
    audit.record("confirmation_given", document_id=doc["document_id"], channel=channel, user_text=user_text,
                 amount=doc["amount"], counterparty=doc["counterparty"], counterparty_account=doc["counterparty_account"],
                 from_account=doc["from_account"])
    try:
        otp = await bank.request_otp(session.client_id, doc["document_id"])
    except BankAPIError as e:
        audit.record("payment_sign_failed", document_id=doc["document_id"], stage="otp", http_status=e.status,
                     message=e.message)
        return [{"type": "error", "message": f"Банк не смог отправить SMS-код ({e.status}). Платёж НЕ отправлен. "
                                              "Попробуйте подтвердить ещё раз через минуту."}]
    session.otp = {"document_id": doc["document_id"], "attempts_left": otp["attemptsLeft"], "sent_to": otp["sentTo"]}
    audit.record("otp_issued", document_id=doc["document_id"], sent_to=otp["sentTo"], expires_in=otp["expiresIn"])
    return [
        {"type": "sms", "document_id": doc["document_id"], "sms_text": otp["simulatedSms"], "sent_to": otp["sentTo"],
         "expires_in": otp["expiresIn"], "attempts_left": otp["attemptsLeft"], "amount": doc["amount"],
         "counterparty": doc["counterparty"]},
        {"type": "final", "text": f"Отправил SMS-код на {otp['sentTo']}. Введите 6 цифр из SMS, чтобы подписать "
                                  f"платёж на {money(doc['amount'])} получателю {doc['counterparty']}. "
                                  "Без кода платёж не уйдёт."},
    ]


async def submit_code(session, bank: BankClient, code: str, channel: str) -> list[dict]:
    o = session.otp
    if not o:
        return [{"type": "error", "message": "Код сейчас не ожидается. Сначала подтвердите черновик."}]
    doc_id = o["document_id"]
    try:
        doc = flatten(await bank.sign(session.client_id, doc_id, code, str(uuid.uuid4())))
    except BankAPIError as e:
        if e.status == 422:
            left = e.extra.get("attemptsLeft")
            audit.record("otp_failed", document_id=doc_id, attempts_left=left, message=e.message)
            if left == 0 or "истёк" in e.message or "не запрашивался" in e.message:
                session.otp = None
                return [{"type": "otp_error", "document_id": doc_id, "attempts_left": 0,
                         "message": e.message + ". Платёж НЕ отправлен. Напишите «да», чтобы получить новый код."}]
            o["attempts_left"] = left
            return [{"type": "otp_error", "document_id": doc_id, "attempts_left": left, "message": e.message}]
        audit.record("payment_sign_failed", document_id=doc_id, stage="sign", http_status=e.status, message=e.message)
        session.otp = None
        if e.status >= 500 or e.status == 0:
            msg = (f"Банк не ответил при подписании ({e.status or 'нет связи'}). Платёж НЕ отправлен, черновик "
                   f"№ {doc_id} сохранён. Напишите «да», чтобы попробовать ещё раз.")
        else:
            msg = f"Банк отклонил подписание: {e.message}. Платёж НЕ отправлен, черновик № {doc_id} сохранён."
        return [{"type": "otp_error", "document_id": doc_id, "attempts_left": 0, "message": msg}]
    session.otp = None
    session.clear_pending()
    audit.record("payment_signed", document_id=doc_id, channel=channel, sign_type="OTP_SMS", status=doc["status"],
                 reference=doc["reference"], received_at=doc["received_at"], amount=doc["amount"],
                 counterparty=doc["counterparty"])
    session.ui_events.append(f"платёж № {doc_id} подписан SMS-кодом и принят банком (статус «{doc['status']}»)")
    tax_note = ""
    tax_id = (getattr(session, "tax_drafts", None) or {}).pop(doc_id, None)
    if tax_id:  # платёж налога ушёл — отмечаем налог уплаченным, резерв пересчитается
        from agent import taxes
        taxes.mark_paid(session.client_id, tax_id)
        audit.record("tax_marked_paid", channel="payment_signed", obligation_id=tax_id, document_id=doc_id)
        tax_note = " Налог отмечен уплаченным — резерв под налоги пересчитан."
    return [
        {"type": "payment_update", "document": doc},
        {"type": "final", "text": f"Готово: платёж № {doc_id} на {money(doc['amount'])} → {doc['counterparty']} "
                                  f"подписан SMS-кодом и принят банком. Статус: «{doc['status']}», референс "
                                  f"{doc['reference']}. Факт подтверждения записан в журнал.{tax_note}"},
    ]


async def decline(session, channel: str, user_text: str | None = None) -> list[dict]:
    d = session.pending_draft or ({"document_id": session.otp["document_id"]} if session.otp else None)
    if not d:
        return [{"type": "error", "message": "Нет платежа, ожидающего подтверждения."}]
    audit.record("confirmation_declined", document_id=d["document_id"], channel=channel, user_text=user_text)
    session.otp = None
    session.clear_pending()
    session.ui_events.append(f"пользователь отказался отправлять черновик № {d['document_id']}")
    return [
        {"type": "payment_update", "document": {"document_id": d["document_id"], "declined": True}},
        {"type": "final", "text": f"Хорошо, платёж НЕ отправлен. Черновик № {d['document_id']} остался в "
                                  "разделе «Документы» — к нему можно вернуться или удалить."},
    ]
