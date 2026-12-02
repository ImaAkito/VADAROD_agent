"""Структурированный журнал аудита: операции агента, вызовы банковского API, факты подтверждения.

Не транскрипт диалога, а запись событий (требование ТЗ «Структурированное логирование»).
Пишется в logs/audit-YYYY-MM-DD.jsonl (одна JSON-запись на строку) и хранится в памяти по сессиям для UI.
Секреты (OTP-коды, токены) в журнал не попадают.
"""
import contextvars
import json
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

current_session: contextvars.ContextVar[str | None] = contextvars.ContextVar("session", default=None)
current_turn: contextvars.ContextVar[str | None] = contextvars.ContextVar("turn", default=None)
current_client: contextvars.ContextVar[int | None] = contextvars.ContextVar("client", default=None)

# Типы событий (для фильтров в UI и проверки жюри)
EVENT_TYPES = {
    "turn_started", "turn_finished", "llm_call", "tool_call", "tool_result", "api_call",
    "draft_prepared", "confirmation_requested", "confirmation_given", "confirmation_declined",
    "otp_issued", "otp_failed", "payment_signed", "payment_sign_failed", "clarification_asked", "error",
    "turn_cancelled", "voice_transcribed", "document_received", "tax_profile_set", "tax_marked_paid",
}


class Audit:
    def __init__(self, log_dir: Path = LOG_DIR, write_file: bool = True):
        self.log_dir = log_dir
        self.write_file = write_file
        self._mem: dict[str, list] = defaultdict(list)
        self._lock = threading.Lock()

    def record(self, event: str, **data) -> dict:
        assert event in EVENT_TYPES, event
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "event_id": uuid.uuid4().hex[:12],
            "event": event,
            "session_id": data.pop("session_id", None) or current_session.get(),
            "turn_id": data.pop("turn_id", None) or current_turn.get(),
            "client_id": data.pop("client_id", None) or current_client.get(),
            **data,
        }
        with self._lock:
            self._mem[entry["session_id"] or "-"].append(entry)
            if self.write_file:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                path = self.log_dir / f"audit-{datetime.now():%Y-%m-%d}.jsonl"
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return entry

    def session(self, session_id: str, turn_id: str | None = None) -> list[dict]:
        with self._lock:
            items = list(self._mem.get(session_id, []))
        return [e for e in items if not turn_id or e["turn_id"] == turn_id]

    def clear(self):
        with self._lock:
            self._mem.clear()


audit = Audit()
