"""Голосовой ввод: оценка надёжности и числа прописью (без модели)."""
from types import SimpleNamespace as NS

from agent.voice import assess, find_amounts, words_to_numbers


def seg(text_len=3.0, logprob=-0.1, no_speech=0.01, comp=1.2):
    return NS(start=0.0, end=text_len, avg_logprob=logprob, no_speech_prob=no_speech, compression_ratio=comp)


def info(d=3.0, speech=None):
    return NS(duration=d, duration_after_vad=speech if speech is not None else d)


def codes(r):
    return {w["code"] for w in r["warnings"]}


def test_numbers_in_words():
    assert words_to_numbers("переведи пятьсот двадцать пять рублей") == [525]
    assert words_to_numbers("две тысячи триста") == [2300]
    assert find_amounts("оплати 1 250,50 Альфе") == [1250.5]


def test_clean_money_command_is_reliable_but_flagged():
    r = assess([seg()], info(), 0.1, "Переведи 500 рублей ООО Альфа")
    assert r["reliable"] and "CHECK_MONEY" in codes(r) and r["amounts"] == [500.0]


def test_noise_hallucination_rejected():
    r = assess([seg(logprob=-0.8)], info(), 0.2, "СПОКОЙНАЯ МУЗЫКА")
    assert not r["reliable"] and "NO_SPEECH" in codes(r)


def test_quiet_money_is_blocked_but_quiet_question_allowed():
    assert not assess([seg()], info(), 0.002, "Переведи 500 рублей")["reliable"]
    assert assess([seg()], info(), 0.002, "Покажи баланс")["reliable"]


def test_low_confidence_money_blocked():
    r = assess([seg(logprob=-0.65)], info(), 0.1, "оплати Альфе пятьсот")
    assert "LOW_CONFIDENCE" in codes(r) and not r["reliable"]


def test_too_short_and_fast():
    assert "TOO_SHORT" in codes(assess([seg(0.3)], info(0.3), 0.1, "да"))
    assert "TOO_FAST" in codes(assess([seg(1.0)], info(1.0), 0.1, "покажи баланс и найди последний платёж Альфе"))
