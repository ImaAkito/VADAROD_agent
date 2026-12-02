"""Прогон зарплатных сценариев на запущенном агенте: python -m scripts.salary_check"""
import httpx

from scripts.nonstandard_check import AGENT, run

CASES = [
    "Какой зарплатный проект мне выбрать?",
    "У меня 3 сотрудника, зарплаты в месяц 6000 рублей. Какую зарплатную программу выбрать?",
    "Фонд зарплаты 6000 в месяц, банк предлагает 0,5% за зачисление. Что выгоднее?",
    "Зарплаты 9000 в месяц, сотрудники снимают по 2000 в банкоматах других банков. Какую программу и карту взять?",
]


def main():
    with httpx.Client() as c:
        for msg in CASES:
            c.post(f"{AGENT}/api/reset")
            run(c, msg)


if __name__ == "__main__":
    main()
