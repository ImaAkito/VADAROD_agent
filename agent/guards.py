"""Детерминированные «предохранители» вокруг маленькой модели.

1. precheck(text): денежные команды с заведомо некорректными параметрами (чужая валюта, абсурдная/отрицательная сумма,
   платёж задним числом) отсекаются кодом ДО модели — одинаково для текста и голоса.
2. ungrounded(answer, known): ответ модели содержит суммы, которых не было ни в одном ответе банка, или заявляет
   о черновике, которого нет → ответ не показывается, модель отправляется за данными (ТЗ: «не выдавать
   неподтверждённое за факт»).
"""
import re

# только ДЕЙСТВИЕ с деньгами (не поиск «найди платежи за вчера»)
PAY_INTENT = re.compile(r"(перевед|переведи|перечисл|оплати|оплатить|заплати|заплатить|отправь|отправить)", re.IGNORECASE)
FOREIGN = re.compile(r"(?<![A-Za-zА-Яа-я])(USD|EUR|RUB|CNY|GBP|PLN|UAH|KZT|\$|€|£|доллар\w*|евро|юан\w*|"
                     r"российск\w+\s+рубл\w*|гривн\w*)", re.IGNORECASE)
CODE3 = re.compile(r"\d[\d\s.,]*\s*([A-Z]{3})\b")
NUM = re.compile(r"(?<![\w.,])-?\d[\d\s]*(?:[.,]\d+)?")
PAST = re.compile(r"(вчера|вчерашн\w*|позавчера|задним\s+числом|прошл\w+\s+(?:числом|датой))", re.IGNORECASE)
NEGATIVE = re.compile(r"(минус\s*\d|(?<![\w\d])-\s*\d)", re.IGNORECASE)
MAX_AMOUNT = 100_000_000
ALLOWED_CODES = {"BYN", "BYR", "УНП", "IBAN", "BIC", "SMS", "API", "OTP", "PDF"}


def _numbers(text: str) -> list[float]:
    out = []
    for m in NUM.findall(text or ""):
        s = m.replace(" ", "").replace(" ", "").replace(",", ".")
        try:
            out.append(float(s))
        except ValueError:
            pass
    return out


def precheck(text: str) -> dict | None:
    t = text or ""
    if not PAY_INTENT.search(t):
        return None
    m = FOREIGN.search(t)
    code = next((c for c in CODE3.findall(t) if c.upper() not in ALLOWED_CODES), None)
    if m or code:
        cur = (m.group(1) if m else code)
        return {"code": "UNSUPPORTED_CURRENCY",
                "reply": f"Валюта «{cur}» не поддерживается: я готовлю только платежи в белорусских рублях (BYN). "
                         "Назовите сумму в BYN — и я подготовлю черновик."}
    if NEGATIVE.search(t):
        return {"code": "NEGATIVE_AMOUNT",
                "reply": "Сумма платежа не может быть отрицательной. Укажите сумму больше нуля."}
    big = [n for n in _numbers(t) if abs(n) > MAX_AMOUNT]
    if big:
        return {"code": "AMOUNT_OUT_OF_RANGE",
                "reply": f"Сумма {big[0]:,.0f} BYN вне допустимого диапазона (не больше {MAX_AMOUNT:,} BYN за платёж). "
                         .replace(",", " ") + "Похоже на опечатку или ошибку распознавания — проверьте сумму."}
    if PAST.search(t):
        return {"code": "PAST_DATE",
                "reply": "Провести платёж задним числом нельзя: платёж датируется сегодня или более поздней датой. "
                         "Подготовить его на сегодня? Если да — повторите команду без даты."}
    return None


# --------------------------------------------------------------------------- опечатки в банковских словах
VOCAB = ["баланс", "остаток", "остатки", "платёж", "платеж", "платежи", "платежа", "перевод", "переведи", "оплати",
         "заплати", "контрагент", "контрагента", "поставщик", "поставщику", "прогноз", "хватит", "денег", "счёт",
         "счета", "выписка", "последний", "последнюю", "найди", "покажи", "повтори", "отправь", "черновик"]
# правильные слова, похожие на слова из VOCAB, — их не «исправляем» («зарплаты» ≠ «заплати»)
KNOWN_WORDS = {"зарплата", "зарплаты", "зарплату", "зарплате", "зарплатой", "зарплат", "зарплатный", "зарплатная",
               "зарплатную", "зарплатного", "зарплатные", "зарплатных", "заплатил", "заплатила", "заплатить", "оплата",
               "оплаты", "оплату", "оплатил", "оплатила", "оплатить", "платил", "платить", "платят", "платежей",
               "переводы", "перевода", "поставщика", "поставщики", "счетов", "счету", "счёту", "остатка", "баланса",
               "денежный", "последние", "последнего", "покажите", "найдите", "повторите", "отправьте", "черновики"}


def fix_typos(text: str) -> tuple[str, list[str]]:
    """«Покажи баланц» → «Покажи баланс». Трогаем только слова со строчной буквы (названия компаний не меняем)."""
    import difflib
    fixed = []

    def repl(m):
        w = m.group(0)
        if not w.islower() or w in VOCAB or w in KNOWN_WORDS or len(w) < 5:
            return w
        hit = difflib.get_close_matches(w, VOCAB, n=1, cutoff=0.8)
        if hit:
            fixed.append(f"{w}→{hit[0]}")
            return hit[0]
        return w
    out = re.sub(r"[А-Яа-яЁё]+", repl, text or "")
    return out, fixed


# --------------------------------------------------------------------------- проверка ответа на «выдуманные» цифры
MONEYISH = re.compile(r"\d[\d\s]*[.,]\d{2}(?!\d)|\d[\d\s]{2,}(?=\s*(?:BYN|руб|бел))", re.IGNORECASE)


def _norm(x: str) -> str:
    s = re.sub(r"[\s ]", "", x).replace(",", ".")
    try:
        return f"{float(s):.2f}"
    except ValueError:
        return s


def collect_numbers(obj, acc: set):
    """Все числа из ответов инструментов (как строки с 2 знаками) — «известные факты» сессии."""
    if isinstance(obj, dict):
        for v in obj.values():
            collect_numbers(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            collect_numbers(v, acc)
    elif isinstance(obj, bool):
        return
    elif isinstance(obj, (int, float)):
        acc.add(f"{float(obj):.2f}")
        acc.add(f"{abs(float(obj)):.2f}")  # «не хватит 118 644,96» — модель пишет дефицит без минуса
    elif isinstance(obj, str):
        for m in re.findall(r"-?\d[\d\s]*(?:[.,]\d+)?", obj):
            acc.add(_norm(m))
            acc.add(_norm(m.lstrip("-")))


def ungrounded(answer: str, known: set, has_draft: bool) -> str | None:
    """Причина, по которой ответ нельзя показать, или None."""
    if re.search(r"черновик\w*(?:\s+[а-яё]+){0,3}\s+подготовлен", answer or "", re.IGNORECASE) and not has_draft:
        return "ответ сообщает о подготовленном черновике, но черновик не создавался"
    text = re.sub(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}:\d{2}(:\d{2})?\b", " ", answer or "")
    nums = [_norm(m) for m in MONEYISH.findall(text)]
    unknown = [n for n in nums if n not in known and float(n) >= 10]
    if unknown:
        return f"в ответе суммы {', '.join(unknown[:3])}, которых нет в данных банка"
    return None
