"""Реквизиты РБ: IBAN (28 символов, BY) и УНП (9 цифр)."""
import re

IBAN_RE = re.compile(r"^BY\d{2}[A-Z]{4}\d{4}[A-Z0-9]{16}$")
UNP_RE = re.compile(r"^\d{9}$")


def _iban_mod97(iban: str) -> int:
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97


def normalize_iban(iban: str) -> str:
    return re.sub(r"\s+", "", iban or "").upper()


def is_valid_iban(iban: str) -> bool:
    iban = normalize_iban(iban)
    return bool(IBAN_RE.match(iban)) and _iban_mod97(iban) == 1


def make_iban(bank_code: str, account: str) -> str:
    """bank_code — 4 буквы, account — 20 символов (4 цифры балансового счёта + 16)."""
    body = bank_code + account
    check = 98 - _iban_mod97("BY00" + body)
    return f"BY{check:02d}{body}"


def is_valid_unp(unp: str) -> bool:
    return bool(UNP_RE.match((unp or "").strip()))
