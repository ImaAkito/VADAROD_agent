"""Поступления и оплата налога на живой модели: python -m scripts.income_tax_check"""
import uuid

import httpx

from scripts.nonstandard_check import AGENT
from scripts.why_check import say

CID = 2000000020
FSZN = "BY42AKBB36020000000000000001"  # пример счёта из «извещения» для демо; реальный — из кабинета плательщика


def main():
    with httpx.Client() as c:
        for msgs in (["Кто мне заплатил в ноябре?"],
                     ["Пришли ли деньги от СтройДома?"],
                     ["Какие у меня налоги и сколько платить?"],
                     ["Заплати взносы в ФСЗН"],
                     [f"Заплати взносы в ФСЗН. Получатель: Управление ФСЗН, УНП 100000000, счёт {FSZN}, "
                      "БИК AKBBBY2X, код платежа в бюджет 05101"]):
            c.post(f"{AGENT}/api/reset")
            c.post(f"{AGENT}/api/taxes/profile", json={"client_id": CID, "regime": "osn"})
            sid = uuid.uuid4().hex[:12]
            print("\n==")
            for m in msgs:
                say(c, sid, m)


if __name__ == "__main__":
    main()
