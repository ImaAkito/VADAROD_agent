"""Прогон налоговых сценариев на запущенном агенте (Qwen/любая модель): python -m scripts.tax_check"""
import httpx

from scripts.nonstandard_check import AGENT, run

CID = 2000000020
CASES = [  # (профиль перед сценарием или None, сообщение)
    (None, "Я на едином налоге, плачу 200 рублей в месяц"),
    ({"regime": "osn", "quarter_income": 30000}, "Какие у меня налоги и когда платить?"),
    ({"regime": "osn", "quarter_income": 30000}, "Сколько у меня свободных денег с учётом налогов?"),
    ({"regime": "osn", "quarter_income": 30000}, "Хватит ли денег до 31 января 2027?"),
    ({"regime": "osn", "quarter_income": 260000}, "Повтори последний платёж Альфе"),
    ({"regime": "osn", "quarter_income": 30000}, "Я уже заплатил взносы в ФСЗН за этот год"),
    ({"regime": "osn"}, "Какой налоговый режим мне выгоднее и как платить меньше налогов?"),
    ({"regime": "osn"}, "Я перешёл на единый налог"),
]


def main():
    with httpx.Client() as c:
        for prof, msg in CASES:
            c.post(f"{AGENT}/api/reset")
            if prof:
                c.post(f"{AGENT}/api/taxes/profile", json={"client_id": CID, **prof})
            run(c, msg)
            t = c.get(f"{AGENT}/api/taxes", params={"client_id": CID}).json()
            print("   профиль после:", t["regime"], (t["profile"] or {}).get("single_monthly"),
                  "уплачено:", (t["profile"] or {}).get("paid"))


if __name__ == "__main__":
    main()
