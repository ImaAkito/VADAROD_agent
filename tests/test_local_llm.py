"""Адаптер локальной модели (OpenAI-совместимый): конвертация форматов и полный ход через фейковый сервер."""
import asyncio
import json

import httpx
import pytest

import bank.main as bm
from agent.audit import audit
from agent.bank_client import BankClient
from agent.llm import LocalLLM, from_openai_response, to_openai_messages
from agent.loop import Session, run_turn


def test_think_tags_and_string_args():
    r = from_openai_response({"choices": [{"finish_reason": "tool_calls", "message": {
        "content": "<think>долго думаю</think>", "tool_calls": [
            {"id": "c1", "function": {"name": "forecast", "arguments": "{\"until\": \"2026-11-30\"}"}}]}}]})
    assert r.stop_reason == "tool_use" and r.content[0].input == {"until": "2026-11-30"}
    assert not any(b.type == "text" for b in r.content)


def test_messages_conversion_roundtrip():
    from types import SimpleNamespace
    msgs = [
        {"role": "user", "content": [{"type": "text", "text": "Привет"}]},
        {"role": "assistant", "content": [SimpleNamespace(type="text", text="Ищу"),
                                          SimpleNamespace(type="tool_use", id="t1", name="get_accounts", input={})]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "{\"ok\":1}"},
                                     {"type": "text", "text": "ещё вопрос"}]},
    ]
    out = to_openai_messages("SYS", msgs)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool", "user"]
    assert out[2]["tool_calls"][0]["function"]["name"] == "get_accounts"
    assert out[3]["tool_call_id"] == "t1"


def test_full_turn_with_fake_openai_server():
    bm.bank.reset()
    audit.write_file = False
    calls = []

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        calls.append(body)
        assert body["tools"] and body["temperature"] == 0
        if len(calls) == 1:
            return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
                "content": None, "tool_calls": [{"id": "x1", "type": "function",
                                                 "function": {"name": "search_payments",
                                                              "arguments": json.dumps({"counterparty": "Гамма"})}}]}}]})
        tool_msg = body["messages"][-1]
        assert tool_msg["role"] == "tool" and "20095197" in tool_msg["content"]
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": "Последний платёж Гамме — 18 ноября, 6 750,80 BYN."}}], "usage": {"prompt_tokens": 10}})

    llm = LocalLLM(transport=httpx.MockTransport(handler))
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))
    s = Session("loc")

    async def go():
        return [e async for e in run_turn(s, llm, bank, "sys", "Найди последний платёж Гамме")]
    evs = asyncio.run(go())
    assert any(e["type"] == "card" and e["kind"] == "payments" for e in evs)
    assert evs[-1]["type"] == "final" and "6 750,80" in evs[-1]["text"]


def test_unavailable_model_is_explained():
    def handler(request):
        raise httpx.ConnectError("refused")
    bm.bank.reset()
    llm = LocalLLM(transport=httpx.MockTransport(handler))
    bank = BankClient(base_url="http://127.0.0.1:8001", transport=httpx.ASGITransport(app=bm.app))

    async def go():
        return [e async for e in run_turn(Session("u"), llm, bank, "sys", "Привет")]
    evs = asyncio.run(go())
    assert evs[-1]["type"] == "error" and "недоступна" in evs[-1]["message"]


def test_trim_history_keeps_pairs_and_last_turn():
    from agent.llm import trim_history
    msgs = [{"role": "system", "content": "S"}]
    for i in range(20):
        msgs += [{"role": "user", "content": f"вопрос {i} " + "x" * 400},
                 {"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}", "type": "function",
                                                                     "function": {"name": "t", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": f"c{i}", "content": "y" * 400},
                 {"role": "assistant", "content": "ответ"}]
    out = trim_history(msgs, 4000)
    assert out[0]["role"] == "system" and out[1]["role"] == "user" and "вопрос 19" in out[-4]["content"]
    assert len(json.dumps(out, ensure_ascii=False)) <= 4000
