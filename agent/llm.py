"""Адаптеры модели.

LocalLLM — локальная модель через OpenAI-совместимый API (Ollama или llama-server): данные не покидают компьютер.
MockLLM  — сценарный «агент» без модели: для тестов и офлайн-подстраховки на демо.
Оба возвращают объект с .content (блоки text / tool_use) и .stop_reason — этот формат использует agent.loop.
Облачных адаптеров нет намеренно: по ТЗ п. 5.1.2 банковские данные нельзя отправлять в публичные LLM.
"""
import itertools
import json
import re
from types import SimpleNamespace

from agent import config


# --------------------------------------------------------------------------- mock

_ids = itertools.count(1)


def _tool(name, **inp):
    return SimpleNamespace(type="tool_use", id=f"toolu_mock_{next(_ids)}", name=name, input=inp)


def _text(t):
    return SimpleNamespace(type="text", text=t)


def _resp(*blocks, stop="tool_use"):
    return SimpleNamespace(content=list(blocks), stop_reason=stop, usage=None)


def _last_user_text(messages) -> str:
    for m in reversed(messages):
        if m["role"] != "user":
            continue
        c = m["content"]
        if isinstance(c, str):
            return c
        texts = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        if texts:
            return " ".join(texts)
    return ""


def _results_this_turn(messages) -> list[dict]:
    out = []
    for m in reversed(messages):
        if m["role"] != "user":
            continue
        blocks = m["content"] if isinstance(m["content"], list) else []
        for b in blocks:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                try:
                    out.insert(0, json.loads(b["content"]))
                except (ValueError, TypeError):
                    out.insert(0, {"raw": b["content"]})
        if any(isinstance(b, dict) and b.get("type") == "text" for b in blocks) or isinstance(m["content"], str):
            break
    return out


def _fmt(x):
    return f"{x:,.2f}".replace(",", " ") + " BYN"


NAMES = {"альф": "Альфа", "бет": "Бета", "гамм": "Гамма"}


class MockLLM:
    """Детерминированные сценарии по ключевым словам — для фронта, тестов и офлайн-подстраховки."""

    async def create(self, system: str, messages: list, tools: list):
        text = _last_user_text(messages).lower()
        if text.startswith("["):  # служебные пометки агента
            text = text.split("]", 1)[-1]
        done = _results_this_turn(messages)
        step = len(done)
        name = next((v for k, v in NAMES.items() if k in text), None)

        if "загружен документ" in text:
            if step == 0:
                return _resp(_tool("pay_document"))
            d = done[-1]
            if "error" in d:
                return _resp(_text(f"(mock) {d['error']} {d.get('what_to_offer', '')}"), stop="end_turn")
            w = "".join(f"\n- ⚠ {x['message']}" for x in d.get("warnings", []) if x["severity"] != "info")
            return _resp(_text(f"(mock) {_fmt(d['amount'])} → {d['counterparty']}.{w}\n\n"
                               "Черновик платежа подготовлен. Подтвердите отправку."), stop="end_turn")

        if "почему" in text or "откуда" in text:
            if step == 0:
                return _resp(_tool("get_audit_trail", scope="last_request"))
            ev = done[-1].get("events", [])
            calls = [e for e in ev if e["event"] == "api_call"]
            lines = "\n".join(f"- {e['method']} {e['path']} → {e['status']} (X-Request-ID {e['request_id'][:8]}…)"
                              for e in calls[:8])
            return _resp(_text(f"(mock) Мой вывод основан на {len(calls)} вызовах API:\n{lines}"), stop="end_turn")

        if "хват" in text or "прогноз" in text:
            if step == 0:
                return _resp(_tool("forecast"))
            f = done[-1]
            if "error" in f:
                return _resp(_text("(mock) Не удалось посчитать прогноз: " + f["error"]), stop="end_turn")
            a, b = f["scenario_known"], f["scenario_extrapolated"]
            return _resp(_text(
                f"(mock) По известным списаниям денег {a['verdict']}: остаток {_fmt(f['balance'])}.\n"
                f"- Если тратить как в среднем ({_fmt(b['per_day'])}/день) — к {f['until']} останется {_fmt(b['remaining'])}.\n"
                f"- Пробелы: " + "; ".join(f["gaps"][:2])), stop="end_turn")

        if "переведи" in text and not re.search(r"\d", text) and not name:
            return _resp(_tool("ask_user", question="Укажите сумму и получателя — без этого я не смогу подготовить платёж.",
                               options=["ООО Альфа", "ООО Бета", "ООО Гамма"]))

        if "повтори" in text or "оплати" in text:
            if not name:
                return _resp(_tool("ask_user", question="Какому получателю повторить платёж?",
                                   options=["ООО Альфа", "ООО Бета", "ООО Гамма"]))
            if step == 0:
                return _resp(_tool("repeat_last_payment", counterparty=name))
            d = done[-1]
            if "error" in d:
                return _resp(_text(f"(mock) {d['error']}. {d.get('what_to_offer', '')}"), stop="end_turn")
            w = "".join(f"\n- ⚠ {x['message']}" for x in d.get("warnings", []) if x["severity"] != "info")
            return _resp(_text(f"(mock) {_fmt(d['amount'])} → {d['counterparty']}, счёт {d['counterparty_account']}.{w}"
                               "\n\nЧерновик платежа подготовлен. Подтвердите отправку."), stop="end_turn")

        if step == 0:
            return _resp(_tool("search_payments", **({"counterparty": name} if name else {})))
        r = done[-1]
        if "error" in r:
            return _resp(_text(f"(mock) {r['error']} {r.get('what_to_offer', '')}"), stop="end_turn")
        if not r.get("count"):
            h = r.get("empty_hint") or {}
            return _resp(_text(f"(mock) Операции не найдены. Данные есть за {h.get('documents_available_period')}."),
                         stop="end_turn")
        p = r["items"][0]
        return _resp(_text(f"(mock) Найдено {r['count']} на {_fmt(r['total'])}. Последний: {p['date']}, "
                           f"{_fmt(p['amount'])}, «{p['purpose']}». Источник: {r['data_source']}, "
                           f"документ № {p['document_id']}."), stop="end_turn")


# --------------------------------------------------------------------------- local / OpenAI-compatible

class LLMUnavailable(Exception):
    """Модель недоступна (сервер не запущен, таймаут, ошибка) — показывается пользователю понятным текстом."""


def _block_text(b) -> str:
    return b.get("text", "") if isinstance(b, dict) else getattr(b, "text", "")


def _btype(b) -> str:
    return b.get("type") if isinstance(b, dict) else getattr(b, "type", "")


def to_openai_messages(system: str, messages: list) -> list[dict]:
    """Наш формат (блоки в стиле Messages API) → формат chat/completions (OpenAI/Ollama)."""
    out = [{"role": "system", "content": system}]
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
            continue
        if m["role"] == "assistant":
            text = "\n".join(_block_text(b) for b in content if _btype(b) == "text").strip()
            calls = [b for b in content if _btype(b) == "tool_use"]
            msg = {"role": "assistant", "content": text or ""}
            if calls:
                msg["tool_calls"] = [{"id": c.id if hasattr(c, "id") else c["id"], "type": "function",
                                      "function": {"name": c.name if hasattr(c, "name") else c["name"],
                                                   "arguments": json.dumps(c.input if hasattr(c, "input") else c["input"],
                                                                           ensure_ascii=False)}} for c in calls]
            out.append(msg)
            continue
        texts = []
        for b in content:
            t = _btype(b)
            if t == "tool_result":
                c = b.get("content")
                out.append({"role": "tool", "tool_call_id": b["tool_use_id"],
                            "content": c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)})
            elif t == "text":
                texts.append(_block_text(b))
            elif t in ("document", "image"):
                texts.append("[Пользователь приложил файл, но локальная модель не умеет читать вложения. "
                             "Попроси ввести реквизиты текстом.]")
        if texts:
            out.append({"role": "user", "content": "\n".join(texts)})
    return out


def trim_history(msgs: list[dict], budget_chars: int) -> list[dict]:
    """Окно маленькой модели ограничено: выкидываем самые старые ходы целиком (с границы user-сообщения),
    не разрывая пары assistant(tool_calls) → tool. Системный промпт и последний ход сохраняются всегда."""
    size = lambda ms: sum(len(json.dumps(m, ensure_ascii=False)) for m in ms)  # noqa: E731
    system, rest = msgs[:1], msgs[1:]
    while size(system + rest) > budget_chars:
        starts = [i for i, m in enumerate(rest) if m["role"] == "user" and i > 0]
        if not starts:
            break
        rest = rest[starts[0]:]
    return system + rest


def to_openai_tools(tools: list) -> list[dict]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}} for t in tools]


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def from_openai_response(data: dict):
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    blocks = []
    text = _THINK_RE.sub("", msg.get("content") or "").strip()
    if text:
        blocks.append(_text(text))
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        args = fn.get("arguments") or "{}"
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}  # модель выдала битый JSON — инструмент вернёт понятную ошибку валидации
        blocks.append(SimpleNamespace(type="tool_use", id=tc.get("id") or f"call_{next(_ids)}",
                                      name=fn.get("name"), input=args if isinstance(args, dict) else {}))
    finish = choice.get("finish_reason")
    stop = "tool_use" if any(b.type == "tool_use" for b in blocks) else ("max_tokens" if finish == "length" else "end_turn")
    u = data.get("usage") or {}
    usage = SimpleNamespace(input_tokens=u.get("prompt_tokens"), output_tokens=u.get("completion_tokens"))
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=usage)


class LocalLLM:
    """Локальная модель (Ollama / vLLM / LM Studio) через OpenAI-совместимый POST /v1/chat/completions.

    Адрес сервера и модель задаются в .env (LOCAL_BASE_URL, LOCAL_MODEL).
    """

    def __init__(self, transport=None):
        import httpx
        headers = {"Authorization": f"Bearer {config.LOCAL_API_KEY}"} if config.LOCAL_API_KEY else {}
        self.client = httpx.AsyncClient(base_url=config.LOCAL_BASE_URL, timeout=config.LOCAL_TIMEOUT, headers=headers,
                                        transport=transport)

    async def create(self, system: str, messages: list, tools: list):
        import httpx
        sys_prompt = system + ("\n/no_think" if config.LOCAL_NO_THINK else "")
        oa_tools = to_openai_tools(tools)
        # замер: ~3 символа на токен (русский текст + JSON). Окно = промпт + схемы инструментов + диалог + ответ.
        # Схемы считаем по факту (их 17 и они растут); 5% запаса. Иначе Ollama молча обрежет НАЧАЛО — системный промпт.
        budget = int((config.LOCAL_NUM_CTX - config.LOCAL_MAX_TOKENS) * 3 * 0.95) - len(json.dumps(oa_tools, ensure_ascii=False))
        body = {
            "model": config.LOCAL_MODEL,
            "messages": trim_history(to_openai_messages(sys_prompt, messages), budget),
            "tools": oa_tools,
            "temperature": 0,
            "max_tokens": config.LOCAL_MAX_TOKENS,
        }
        try:
            r = await self.client.post("/chat/completions", json=body)
        except httpx.TimeoutException as e:
            raise LLMUnavailable(f"Локальная модель не ответила за {config.LOCAL_TIMEOUT:.0f} с") from e
        except httpx.HTTPError as e:
            raise LLMUnavailable(f"Локальная модель недоступна ({config.LOCAL_BASE_URL}) — запущен ли Ollama?") from e
        if r.status_code >= 400:
            raise LLMUnavailable(f"Локальная модель вернула ошибку {r.status_code}: {r.text[:200]}")
        return from_openai_response(r.json())


def make_llm():
    if config.LLM_MODE == "mock":
        return MockLLM()
    if config.LLM_MODE == "local":
        return LocalLLM()
    raise RuntimeError(f"LLM_MODE={config.LLM_MODE!r} не поддерживается: в .env укажите local (локальная модель) "
                       "или mock (демо без модели)")
