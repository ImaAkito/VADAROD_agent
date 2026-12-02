"""Подбор зарплатной программы для ИП-работодателя по тарифам Сбер Банка (Сборник вознаграждений с 09.11.2026).

Код сравнивает две программы, доступные новым клиентам, и подбирает карту сотрудникам. Модель только собирает
вводные и пересказывает результат. Тарифы и источники — docs/SALARY_PACKAGES.md.

Ограничение: в «Бизнес+» комиссия за зачисление «от 0,01% до 2,00% по соглашению сторон». Без ставки, которую
предложил банк, точной суммы нет — тогда считаем диапазон и ставку безубыточности.
"""
SOURCE = "Сбер Банк, Сборник вознаграждений, гл. 6 (с 09.11.2026); sber.by/page/salary-packages"
AS_OF = "02.12.2026"

RATE_MIN, RATE_MAX = 0.01, 2.00          # % от суммы зачисления, «Бизнес+», по соглашению сторон
VMESTE_RKO_FEE = 40.00                   # пакет РКО «Сбер Бизнес Плюс», BYN/мес; зачисление зарплаты в нём бесплатно
PAPER_LIST_FEE = 20.00                   # за список на бумаге, к любой программе

PROGRAMS = {
    "vmeste": {"name": "«Вместе к успеху»", "crediting": "0 — включено в пакет РКО",
               "condition": "Нужен пакет РКО «Сбер Бизнес Плюс» (40 BYN/мес) или «Предприниматель плюс»"},
    "biznes_plus": {"name": "«Бизнес+»", "crediting": "от 0,01% до 2,00% от суммы по соглашению с банком",
                    "condition": "Без смены пакета РКО"},
}
CLOSED = ["«Бизнес» (Классик / Голд / Платинум) — новых клиентов не подключают с 01.06.2026"]

# карты сотрудникам в программах «Бизнес+» и «Вместе к успеху»
CARDS = [
    {"id": "sbercard", "name": "СберКарта", "atm_other_free": 1500, "sms": "2 BYN/мес",
     "free_if": "зарплата на карту от 0,01 BYN или траты от 350 BYN/мес, иначе 3,99 BYN/мес"},
    {"id": "youth", "name": "СберКарта Молодёжная (14–24 лет)", "atm_other_free": 300, "sms": "бесплатно",
     "free_if": "условия на сайте не расписаны по картам — уточнить в банке"},
    {"id": "premium", "name": "Белкарт Премиум", "atm_other_free": 150, "sms": "3,99 BYN/мес",
     "free_if": "условия на сайте не расписаны по картам — уточнить в банке"},
]
ATM_OVER_FEE = "4% (минимум 5 BYN)"


def _m(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",") + " BYN"


def compare(payroll_month: float, employees: int | None = None, offered_rate: float | None = None,
            current_rko_fee: float = 0.0, cash_other_atm: float | None = None, young: bool = False,
            paper_lists: bool = False) -> dict:
    """payroll_month — сумма зарплат к зачислению в месяц; offered_rate — ставка «Бизнес+» в % (если банк назвал);
    current_rko_fee — сколько ИП уже платит за пакет РКО в Сбере (переход на «Сбер Бизнес Плюс» стоит разницу)."""
    if payroll_month <= 0:
        raise ValueError("Фонд зарплаты должен быть больше нуля")
    if offered_rate is not None and not RATE_MIN <= offered_rate <= RATE_MAX:
        raise ValueError(f"Ставка {offered_rate}% вне диапазона тарифа {RATE_MIN}–{RATE_MAX}%")
    extra = PAPER_LIST_FEE if paper_lists else 0.0
    vmeste = round(max(VMESTE_RKO_FEE - current_rko_fee, 0.0) + extra, 2)
    plus_min = round(payroll_month * RATE_MIN / 100 + extra, 2)
    plus_max = round(payroll_month * RATE_MAX / 100 + extra, 2)
    plus_offer = round(payroll_month * offered_rate / 100 + extra, 2) if offered_rate is not None else None
    breakeven = round((vmeste - extra) / payroll_month * 100, 3) if vmeste > extra else 0.0

    if plus_offer is not None:
        best = "vmeste" if vmeste <= plus_offer else "biznes_plus"
        diff = abs(plus_offer - vmeste)
        verdict = (f"Выгоднее {PROGRAMS[best]['name']}: {_m(min(vmeste, plus_offer))} в месяц против "
                   f"{_m(max(vmeste, plus_offer))} (экономия {_m(diff)} в месяц, {_m(diff * 12)} в год).")
    elif breakeven <= RATE_MIN:
        best, verdict = "vmeste", ("«Вместе к успеху» выгоднее при любой ставке «Бизнес+»: даже минимальные "
                                   f"0,01% от {_m(payroll_month)} не меньше {_m(vmeste)}.")
    elif breakeven >= RATE_MAX:
        best, verdict = "biznes_plus", ("«Бизнес+» выгоднее при любой ставке: даже 2% от фонда зарплаты "
                                        f"({_m(plus_max)}) не больше {_m(vmeste)} за пакет РКО.")
    else:
        best = None
        verdict = (f"Зависит от ставки, которую предложит банк: если она выше {breakeven:.2f}%".replace(".", ",") + ", выгоднее "
                   f"«Вместе к успеху» ({_m(vmeste)} в месяц), если ниже — «Бизнес+».")

    # карта сотрудникам
    card = CARDS[1] if young and (cash_other_atm is None or cash_other_atm <= CARDS[1]["atm_other_free"]) else CARDS[0]
    card_notes = []
    if cash_other_atm is not None and cash_other_atm > card["atm_other_free"]:
        over = cash_other_atm - card["atm_other_free"]
        card_notes.append(f"Снятие {_m(cash_other_atm)} в банкоматах других банков больше бесплатного лимита "
                          f"{_m(card['atm_other_free'])}: сверх — {ATM_OVER_FEE} (≈ {_m(max(over * 0.04, 5))} в месяц "
                          "на сотрудника). В банкоматах Сбер Банка снятие без ограничений.")
    card_notes.append("Для сотрудника карта бесплатна при любом зачислении зарплаты на неё.")

    assumptions = [f"Тарифы Сбер Банка на {AS_OF}; ставка «Бизнес+» — по соглашению с банком (0,01–2,00%)."]
    if current_rko_fee:
        assumptions.append(f"Вы уже платите {_m(current_rko_fee)} за пакет РКО в Сбере — переход на «Сбер Бизнес "
                           "Плюс» стоит разницу.")
    else:
        assumptions.append("Пакет РКО «Сбер Бизнес Плюс» оплачивается целиком (40 BYN): у вас нет пакета РКО в Сбере "
                           "или он не учтён. Он включает и неограниченные платежи — это не только зарплата.")
    return {
        "payroll_month": payroll_month, "employees": employees, "offered_rate": offered_rate,
        "options": [
            {"id": "vmeste", **PROGRAMS["vmeste"], "cost_month": vmeste},
            {"id": "biznes_plus", **PROGRAMS["biznes_plus"], "cost_month": plus_offer,
             "cost_range": [plus_min, plus_max]},
        ],
        "best": best, "breakeven_rate": breakeven, "verdict": verdict,
        "employee_card": card, "card_notes": card_notes, "cards": CARDS, "closed": CLOSED,
        "assumptions": assumptions, "source": SOURCE,
        "disclaimer": "Сравнение по публичным тарифам банка, не предложение банка. Итоговые условия — в договоре.",
    }
