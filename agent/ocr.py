"""OCR фото и сканов счетов: Tesseract 5 (rus+eng) локально — изображения никуда не отправляются.

Классический OCR выбран сознательно: он ошибается ЗАМЕТНО (низкая уверенность, мусор), а не «дорисовывает» цифры.
Опечатки в реквизитах дополнительно ловят проверки IBAN (контрольный ключ) и УНП в documents/prepare_payment.
Обработка: EXIF-поворот → оценка резкости и размера → автоповорот (OSD) → распознавание + средняя уверенность слов.
"""
import io
import os
import shutil
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent.parent
MIN_SIDE = 900          # меньше — текст счёта не прочитать
BLUR_THRESHOLD = 60.0   # дисперсия лапласиана: ниже — фото нечёткое
MAX_PIXELS = 40_000_000  # защита от «бомб» — картинок, раздувающихся в памяти
MIN_CONFIDENCE = 55     # средняя уверенность Tesseract по словам (0–100)


def _tesseract_cmd() -> str | None:
    cand = [os.getenv("TESSERACT_CMD"), shutil.which("tesseract"),
            r"C:\Program Files\Tesseract-OCR\tesseract.exe", "/usr/bin/tesseract", "/opt/homebrew/bin/tesseract"]
    return next((c for c in cand if c and Path(c).exists()), None)


def _tessdata() -> str | None:
    local = ROOT / "models" / "tessdata"
    return str(local) if (local / "rus.traineddata").exists() else os.getenv("TESSDATA_PREFIX")


def available() -> bool:
    """Tesseract установлен И есть русский язык (models/tessdata, TESSDATA_PREFIX или папка Tesseract).
    Без языка распознавание счёта бессмысленно — агент честно попросит PDF."""
    cmd = _tesseract_cmd()
    if not cmd:
        return False
    dirs = [ROOT / "models" / "tessdata", Path(os.getenv("TESSDATA_PREFIX") or "."), Path(cmd).parent / "tessdata"]
    if not any((d / "rus.traineddata").exists() for d in dirs):
        return False
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return True


def _config(extra: str = "") -> str:
    td = _tessdata()
    if td:  # через переменную окружения: путь с пробелами/кавычками в --tessdata-dir ломается на Windows
        os.environ["TESSDATA_PREFIX"] = td
    return extra


def sharpness(gray: Image.Image) -> float:
    """Дисперсия лапласиана — стандартная мера резкости (чем меньше, тем сильнее размыто)."""
    a = np.asarray(gray, dtype=np.float32)
    lap = (-4 * a[1:-1, 1:-1] + a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:])
    return float(lap.var())


# кириллица/символы, которые OCR путает с латиницей в IBAN
_CONFUSABLE = str.maketrans({"В": "B", "У": "Y", "О": "O", "Р": "P", "С": "C", "Е": "E", "Н": "H", "К": "K",
                             "М": "M", "Т": "T", "А": "A", "Х": "X", "З": "3", "$": "S", "Ѕ": "S", "І": "I"})
_IBAN_CANDIDATE = __import__("re").compile(r"[BВ][YУ][0-9A-ZА-ЯЁ$Ѕ ]{24,44}")


def normalize_ibans(text: str) -> str:
    """«BY02BPSB30121 962750139330000» / «ВУО2ВР$В…» → «BY02BPSB30121962750139330000».
    Склейка и замена похожих символов; правильность потом проверит контрольный ключ (не «угадываем» цифры)."""
    import re

    def fix(m):
        raw = m.group(0)
        s = raw.translate(_CONFUSABLE).replace(" ", "")
        if len(s) < 28:
            return raw
        cand = s[:28]
        # в позициях 2–3 и 8–11 IBAN РБ стоят цифры: O→0 только там
        cand = cand[:2] + cand[2:4].replace("O", "0") + cand[4:8] + cand[8:12].replace("O", "0") + cand[12:]
        if re.fullmatch(r"BY\d{2}[A-Z]{4}\d{4}[A-Z0-9]{16}", cand):
            return cand + s[28:] + (" " if raw.endswith(" ") else "")
        return raw
    return _IBAN_CANDIDATE.sub(fix, text)


def recognize(data: bytes) -> dict:
    """→ {ok, text, confidence, rotated, warnings[{code,severity,message}]}"""
    import pytesseract
    pytesseract.pytesseract.tesseract_cmd = _tesseract_cmd()
    warnings = []

    def w(code, severity, message):
        warnings.append({"code": code, "severity": severity, "message": message})

    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS:
            raise ValueError("too large")
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception:  # noqa: BLE001
        w("BAD_IMAGE", "block", "Изображение не открывается — пришлите другое фото или PDF.")
        return {"ok": False, "text": "", "confidence": 0, "rotated": 0, "warnings": warnings}
    if img.width * img.height > MAX_PIXELS:
        w("BAD_IMAGE", "block", "Изображение слишком большое — пришлите фото обычного размера или PDF.")
        return {"ok": False, "text": "", "confidence": 0, "rotated": 0, "warnings": warnings}
    if min(img.size) < MIN_SIDE // 2:
        w("TOO_SMALL", "block", f"Фото слишком мелкое ({img.width}×{img.height}) — сфотографируйте счёт ближе.")
        return {"ok": False, "text": "", "confidence": 0, "rotated": 0, "warnings": warnings}
    if min(img.size) < MIN_SIDE:
        k = MIN_SIDE / min(img.size)
        img = img.resize((int(img.width * k), int(img.height * k)), Image.LANCZOS)
    gray = ImageOps.grayscale(img)
    sharp = sharpness(gray)

    rotated = 0
    try:  # автоповорот: перевёрнутое/боком фото
        osd = pytesseract.image_to_osd(gray, config=_config("--psm 0"), output_type=pytesseract.Output.DICT)
        rotated = int(osd.get("rotate", 0)) % 360
        if rotated and float(osd.get("orientation_conf", 0)) > 1.0:
            gray = gray.rotate(-rotated, expand=True)
            w("ROTATED", "info", f"Фото было повёрнуто на {rotated}° — выровнял автоматически.")
        else:
            rotated = 0
    except pytesseract.TesseractError:
        pass  # мало текста для определения ориентации — распознаём как есть

    d = pytesseract.image_to_data(gray, lang="rus+eng", config=_config("--psm 3"),
                                  output_type=pytesseract.Output.DICT)
    confs = [float(c) for c, t in zip(d["conf"], d["text"]) if t.strip() and float(c) >= 0]
    conf = round(sum(confs) / len(confs), 1) if confs else 0.0
    # текст с переносами строк — как в документе
    lines: dict = {}
    for i, t in enumerate(d["text"]):
        if t.strip():
            lines.setdefault((d["block_num"][i], d["par_num"][i], d["line_num"][i]), []).append(t)
    text = normalize_ibans("\n".join(" ".join(v) for _, v in sorted(lines.items())))

    if sharp < BLUR_THRESHOLD and conf < 70:
        heavy = conf < MIN_CONFIDENCE or sharp < 10
        w("BLURRY", "block" if heavy else "warning",
          "Фото нечёткое — " + ("текст не прочитать надёжно, сфотографируйте ещё раз при хорошем свете."
                                if heavy else "проверьте реквизиты по оригиналу."))
    elif conf < MIN_CONFIDENCE:
        w("LOW_OCR_CONFIDENCE", "block", f"Текст распознан ненадёжно (уверенность {conf:.0f}%) — пришлите фото "
                                         "чётче или PDF.")
    elif conf < 80:
        w("CHECK_OCR", "warning", f"Текст распознан с фото (уверенность {conf:.0f}%) — сверьте реквизиты и сумму "
                                  "с оригиналом перед подтверждением.")
    else:
        w("FROM_PHOTO", "info", f"Текст распознан с фото (уверенность {conf:.0f}%).")
    ok = not any(x["severity"] == "block" for x in warnings)
    return {"ok": ok, "text": text, "confidence": conf, "rotated": rotated, "sharpness": round(sharp, 1),
            "warnings": warnings}
