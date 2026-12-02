"""Все клиенты организаторов через основные сценарии: python -m scripts.clients_check

Ищем падения и выдуманные ответы на «неудобных» данных: клиент без счетов, чужой счёт с остатком, пустая история.
"""
import json
import time
import uuid

import httpx

AGENT = "http://127.0.0.1:8000"
ASKS = ["Покажи баланс", "Найди мой последний платёж", "Хватит ли мне денег до конца месяца?",
        "Повтори последний платёж"]


def say(c, sid, cid, text):
    ev, t = [], time.time()
    with c.stream("POST", f"{AGENT}/api/chat", json={"session_id": sid, "client_id": cid, "message": text},
                  timeout=300) as r:
        for line in r.iter_lines():
            if line.startswith("data: "):
                ev.append(json.loads(line[6:]))
    calls = [e["name"] for e in ev if e["type"] == "tool_call"]
    fails = [e["summary"][:90] for e in ev if e["type"] == "tool_result" and not e["ok"]]
    final = " ".join((e.get("text") or e.get("message") or e.get("question") or "") for e in ev
                     if e["type"] in ("final", "error", "clarify")).replace("\n", " ")
    crash = any("Внутренняя ошибка" in (e.get("summary") or "") for e in ev)
    print(f"  > {text} ({time.time() - t:.0f}s) {calls}{' ✖ ' + str(fails) if fails else ''}"
          f"{' 💥CRASH' if crash else ''}\n    → {final[:200]}")
    return crash


def main():
    with httpx.Client() as c:
        c.post(f"{AGENT}/api/reset")
        clients = c.get(f"{AGENT}/api/clients").json()
        clients = clients.get("items", clients) if isinstance(clients, dict) else clients
        crashes = 0
        for cl in clients:
            cid = cl.get("id") or cl.get("client_id")
            print(f"\n== {cid} {cl.get('name', '')}")
            sid = uuid.uuid4().hex[:12]
            for a in ASKS:
                crashes += say(c, sid, cid, a)
        print(f"\nКлиентов: {len(clients)}, внутренних ошибок: {crashes}")


if __name__ == "__main__":
    main()
