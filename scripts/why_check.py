"""«Почему ты так решил?» на живой модели: после сценария, после сбоя банка и после уточнения.

Каждый сценарий — одна сессия из нескольких сообщений. Проверяем: агент вызвал get_audit_trail и в ответе есть
опора на журнал (эндпоинт / шаги), без выдуманных цифр. Запуск: python -m scripts.why_check
"""
import json
import time
import uuid

import httpx

AGENT = "http://127.0.0.1:8000"
CASES = [
    ("после сценария", None, ["Повтори последний платёж Альфе", "Почему ты так решил?"]),
    ("после сбоя банка", {"target": "documents", "status": 500, "times": 3},
     ["Найди мой последний платёж Гамме", "Почему не получилось?"]),
    ("после уточнения", None, ["Переведи денег", "Почему ты меня переспросил?"]),
    ("откуда данные", None, ["Хватит ли мне денег до конца месяца?", "Откуда эти цифры?"]),
]


def say(c, sid, text):
    ev, t = [], time.time()
    with c.stream("POST", f"{AGENT}/api/chat", json={"session_id": sid, "message": text}, timeout=300) as r:
        for line in r.iter_lines():
            if line.startswith("data: "):
                ev.append(json.loads(line[6:]))
    calls = [e["name"] for e in ev if e["type"] == "tool_call"]
    final = " ".join((e.get("text") or e.get("message") or e.get("question") or "") for e in ev
                     if e["type"] in ("final", "error", "clarify")).replace("\n", " ")
    print(f"  > {text} ({time.time() - t:.0f}s) calls={calls}\n    → {final[:420]}")
    return calls, final


def main():
    ok = 0
    with httpx.Client() as c:
        for name, fault, msgs in CASES:
            c.post(f"{AGENT}/api/reset")
            if fault:
                c.post(f"{AGENT}/api/faults", json=fault)
            sid = uuid.uuid4().hex[:12]
            print(f"\n== {name}")
            for m in msgs[:-1]:
                say(c, sid, m)
            c.delete(f"{AGENT}/api/faults")
            calls, final = say(c, sid, msgs[-1])
            good = "get_audit_trail" in calls and "подтверждённые" not in final
            ok += good
            print("   ", "OK" if good else "ПРОВЕРИТЬ ВРУЧНУЮ")
    print(f"\nИтого: {ok}/{len(CASES)}")


if __name__ == "__main__":
    main()
