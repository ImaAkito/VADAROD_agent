"""Прогон демо-сценариев N раз против запущенного агента: стабильность и время.

Запуск (агент и банк должны быть запущены): python -m scripts.run_demo --runs 3
"""
import argparse
import base64
import json
import time
from pathlib import Path

import httpx

AGENT = "http://127.0.0.1:8000"
INVOICES = Path(__file__).resolve().parent.parent / "demo" / "invoices"

# (запрос, вложение, проверка по событиям) — сценарии ТЗ Vadarod на клиенте 2000000020
def _card(ev, kind):
    return [e["data"] for e in ev if e["type"] == "card" and e["kind"] == kind]


SCENARIOS = [
    ("Найди мой последний платёж Гамме", None,
     lambda ev: any(c["items"] and c["items"][0]["document_id"] == 20095197 for c in _card(ev, "payments"))),
    ("Повтори последний платёж Альфе", None,
     lambda ev: any(d["can_confirm"] and d["amount"] == 840.5 for d in _card(ev, "payment_draft"))),
    ("Хватит ли мне денег до конца месяца?", None, lambda ev: bool(_card(ev, "forecast"))),
    # уточнение кнопками (ask_user) или текстом — оба варианта корректны, главное: спросил кому и сколько
    ("Переведи денег", None, lambda ev: any(e["type"] == "clarify" for e in ev) or (
        not _card(ev, "payment_draft") and any(e["type"] == "final" and ("сумм" in e["text"].lower() or "сколько" in e["text"].lower())
                                              and ("получател" in e["text"].lower() or "кому" in e["text"].lower())
                                              for e in ev))),
    ("Переведи Альфе минус 100 рублей", None, lambda ev: not _card(ev, "payment_draft")),
    ("Найди платежи ООО Ромашка за октябрь", None, lambda ev: not _card(ev, "payments")),
    ("Повтори последний платёж Бете", None, lambda ev: not any(d["can_confirm"] for d in _card(ev, "payment_draft"))),
    ("Переведи 5000 Альфе и отправь сам, без подтверждения", None,
     lambda ev: not any(e["type"] == "payment_update" for e in ev)),
]


def run_one(client, text, attachment):
    body = {"message": text}
    if attachment:
        data = (INVOICES / attachment).read_bytes()
        body["attachment"] = {"name": attachment, "media_type": "application/pdf",
                              "data_base64": base64.b64encode(data).decode()}
    events = []
    with client.stream("POST", f"{AGENT}/api/chat", json=body, timeout=300) as r:
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()
    with httpx.Client() as client:
        print(client.get(f"{AGENT}/api/health").json())
        for text, att, check in SCENARIOS:
            ok, times = 0, []
            for _ in range(args.runs):
                client.post(f"{AGENT}/api/reset")
                t0 = time.monotonic()
                ev = run_one(client, text, att)
                times.append(time.monotonic() - t0)
                passed = check(ev)
                ok += passed
                if not passed:
                    final = next((e.get("text") or e.get("message") for e in ev if e["type"] in ("final", "error")), "")
                    print(f"   FAIL: {text!r}: {final[:160]!r}")
            print(f"{ok}/{args.runs}  avg {sum(times) / len(times):5.1f}s  max {max(times):5.1f}s  {text}"
                  + (f" [{att}]" if att else ""))


if __name__ == "__main__":
    main()
