"""Голосовой ввод: локальное распознавание речи (faster-whisper), звук никуда не отправляется.

Главное правило: распознанный текст НЕ выполняется сам. Он возвращается в поле ввода, человек его видит,
при необходимости правит и сам нажимает «Отправить». Здесь же — оценка надёжности распознавания
(шум, тихо, быстро, слишком коротко) и подсветка сумм для финансовых команд.
"""
import math
import os
import re
import tempfile
import threading
from pathlib import Path

from agent import config

_model = None
_lock = threading.Lock()

MAX_AUDIO_BYTES = 6 * 1024 * 1024
MAX_SECONDS = 40


def _model_path() -> str:
    if config.WHISPER_MODEL:
        return config.WHISPER_MODEL
    local = Path(__file__).resolve().parent.parent / "models" / "whisper-small"
    return str(local) if (local / "model.bin").exists() else "small"  # «small» скачается с Hugging Face


def get_model():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel
            _model = WhisperModel(_model_path(), device="cpu", compute_type="int8",
                                  cpu_threads=max(2, (os.cpu_count() or 4) // 2))
        return _model


# --------------------------------------------------------------------------- числа прописью → цифры
_UNITS = {"ноль": 0, "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
          "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
          "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17,
          "восемнадцать": 18, "девятнадцать": 19}
_TENS = {"двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70,
         "восемьдесят": 80, "девяносто": 90}
_HUNDREDS = {"сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500, "шестьсот": 600,
             "семьсот": 700, "восемьсот": 800, "девятьсот": 900}
_SCALES = {"тысяча": 1000, "тысячи": 1000, "тысяч": 1000, "миллион": 1_000_000, "миллиона": 1_000_000,
           "миллионов": 1_000_000}
_NUM_WORDS = set(_UNITS) | set(_TENS) | set(_HUNDREDS) | set(_SCALES)


def words_to_numbers(text: str) -> list[int]:
    """«пятьсот двадцать пять» → [525]; «две тысячи» → [2000]. Последовательности числительных → числа."""
    out, cur, total, in_num = [], 0, 0, False
    for w in re.findall(r"[а-яё]+|\d+", (text or "").lower()) + ["."]:
        if w in _UNITS or w in _TENS or w in _HUNDREDS:
            cur += _UNITS.get(w) or _TENS.get(w) or _HUNDREDS.get(w)
            in_num = True
        elif w in _SCALES:
            total += max(cur, 1) * _SCALES[w]
            cur, in_num = 0, True
        else:
            if in_num:
                out.append(total + cur)
            cur, total, in_num = 0, 0, False
    return out


# Типичные «галлюцинации» Whisper на шуме/тишине (из обучающих субтитров)
HALLUCINATIONS = re.compile(r"(спокойная музыка|музыка|продолжение следует|субтитры|редактор субтитров|"
                            r"спасибо за просмотр|подписывайтесь|аплодисменты|смех|\[.*?\]|♪)", re.IGNORECASE)

MONEY_WORDS = re.compile(r"(перевед|переведи|оплат|заплат|плат[её]ж|отправ|перечисл|рубл|byn|бел)", re.IGNORECASE)


def find_amounts(text: str) -> list[float]:
    nums = [float(x.replace(" ", "").replace(",", ".")) for x in re.findall(r"\d[\d ]*(?:[.,]\d{1,2})?", text or "")
            if x.strip()]
    return nums + [float(n) for n in words_to_numbers(text)]


# --------------------------------------------------------------------------- распознавание
def assess(segments: list, info, rms: float, text: str) -> dict:
    """Чистая функция оценки надёжности — тестируется без модели."""
    warnings = []

    def w(code, msg):
        warnings.append({"code": code, "message": msg})

    dur = float(getattr(info, "duration", 0) or 0)
    speech = float(getattr(info, "duration_after_vad", dur) or 0)
    words = len(re.findall(r"\w+", text))
    total = sum(max(s.end - s.start, 0.01) for s in segments) or 1
    conf = sum(math.exp(s.avg_logprob) * max(s.end - s.start, 0.01) for s in segments) / total if segments else 0.0
    no_speech = max((s.no_speech_prob for s in segments), default=1.0)
    compression = max((s.compression_ratio for s in segments), default=0.0)

    if dur < 0.6:
        w("TOO_SHORT", "Запись слишком короткая — нажмите микрофон и скажите фразу целиком.")
    if rms < 0.008:
        w("TOO_QUIET", "Очень тихо — говорите громче или ближе к микрофону.")
    hallucination = bool(HALLUCINATIONS.search(text)) and words <= 6
    if not text.strip() or speech < 0.3 or no_speech > 0.8 or hallucination:
        w("NO_SPEECH", "Речь не распознана (похоже на шум). Повторите, пожалуйста.")
    if text.strip() and conf < 0.45:
        w("UNRELIABLE", "Распознавание ненадёжно — повторите фразу в более тихом месте.")
    elif text.strip() and conf < 0.55:
        w("LOW_CONFIDENCE", "Распознал неуверенно (шум, несколько голосов или неразборчиво). Проверьте текст или "
                            "повторите в тишине.")
    if speech > 0 and words / speech > 4.0:
        w("TOO_FAST", "Быстрая речь — проверьте, правильно ли распознаны слова и числа.")
    if compression > 2.4:
        w("REPETITIVE", "Похоже на сбой распознавания (повторы) — повторите фразу.")
    money = bool(MONEY_WORDS.search(text)) or bool(find_amounts(text))
    amounts = find_amounts(text)
    if money:
        w("CHECK_MONEY", "В команде есть деньги: проверьте сумму и получателя перед отправкой."
          + (f" Распознанная сумма: {', '.join(f'{a:g}' for a in amounts)}." if amounts else " Сумма не названа."))
    blocking = {"TOO_SHORT", "NO_SPEECH", "REPETITIVE", "UNRELIABLE"} | ({"LOW_CONFIDENCE", "TOO_QUIET"} if money else set())
    reliable = not any(x["code"] in blocking for x in warnings)
    return {"text": text.strip(), "confidence": round(conf, 2), "duration": round(dur, 1),
            "speech_seconds": round(speech, 1), "warnings": warnings, "amounts": amounts, "money": money,
            "reliable": reliable}


def transcribe(audio: bytes, suffix: str = ".webm") -> dict:
    if len(audio) > MAX_AUDIO_BYTES:
        return {"text": "", "reliable": False, "confidence": 0, "duration": 0, "amounts": [], "money": False,
                "warnings": [{"code": "TOO_LONG", "message": f"Запись слишком длинная — не больше {MAX_SECONDS} с."}]}
    from faster_whisper.audio import decode_audio
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
        f.write(audio)
        path = f.name
    try:
        try:
            samples = decode_audio(path)
        except Exception:  # noqa: BLE001 — битый файл / неподдерживаемый формат
            return {"text": "", "reliable": False, "confidence": 0, "duration": 0, "amounts": [], "money": False,
                    "warnings": [{"code": "BAD_AUDIO", "message": "Не удалось прочитать запись. Попробуйте ещё раз."}]}
        rms = float((samples ** 2).mean() ** 0.5) if len(samples) else 0.0
        if len(samples) / 16000 > MAX_SECONDS:
            samples = samples[: MAX_SECONDS * 16000]
        segs, info = get_model().transcribe(samples, language="ru", vad_filter=True, beam_size=1,
                                            condition_on_previous_text=False,
                                            initial_prompt="Платёж, перевод, остаток, BYN, ООО, УНП.")
        segs = list(segs)
        return assess(segs, info, rms, " ".join(s.text.strip() for s in segs))
    finally:
        os.unlink(path)
