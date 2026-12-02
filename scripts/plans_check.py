"""Плановые события и сводка на живой модели — одна сессия: python -m scripts.plans_check"""
import uuid

import httpx

from scripts.nonstandard_check import AGENT
from scripts.why_check import say

MSGS = [
    "Аренда 1500 рублей каждое 28-е число",
    "Жду 8000 от заказчика 29 ноября",
    "Что у меня запланировано?",
    "Хватит ли мне денег до конца месяца?",
    "Утренняя сводка",
]


def main():
    with httpx.Client() as c:
        c.post(f"{AGENT}/api/reset")
        sid = uuid.uuid4().hex[:12]
        for m in MSGS:
            say(c, sid, m)
        print("\nЗапланировано:", c.get(f"{AGENT}/api/summary").json()["items"])


if __name__ == "__main__":
    main()
