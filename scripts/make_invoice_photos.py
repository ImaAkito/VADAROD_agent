"""Тестовые «фото» счетов из PDF (demo/invoices) → demo/invoices/photos/*.jpg

Имитируют съёмку телефоном: небольшой наклон, шум, JPEG; плюс плохие случаи — перевёрнуто, размыто, мелко.
Запуск: python -m scripts.make_invoice_photos   (нужен pypdfium2: pip install pypdfium2)
"""
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageFilter

SRC = Path(__file__).resolve().parent.parent / "demo" / "invoices"
OUT = SRC / "photos"


def render(pdf: str, scale: float = 2.2) -> Image.Image:
    page = pdfium.PdfDocument(str(SRC / pdf))[0]
    img = page.render(scale=scale).to_pil().convert("RGB")
    w, h = img.size
    return img.crop((0, 0, w, int(h * 0.55)))  # верхняя часть листа — там весь текст счёта


def photo_like(img: Image.Image, angle=2.0, noise=10, seed=0) -> Image.Image:
    img = img.rotate(angle, expand=True, fillcolor=(235, 233, 228), resample=Image.BICUBIC)
    a = np.asarray(img).astype(np.int16)
    rng = np.random.default_rng(seed)
    a = np.clip(a + rng.normal(0, noise, a.shape) - 12, 0, 255).astype(np.uint8)  # шум + чуть темнее
    return Image.fromarray(a)


def save(img: Image.Image, name: str, quality=80):
    img.save(OUT / name, "JPEG", quality=quality)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    save(photo_like(render("01_alfa_ok.pdf")), "p01_alfa_ok.jpg")
    save(photo_like(render("02_alfa_changed_iban.pdf"), angle=-1.5, seed=1), "p02_alfa_changed_iban.jpg")
    save(photo_like(render("01_alfa_ok.pdf"), angle=1.0, seed=2).rotate(180, expand=True), "p03_upside_down.jpg")
    save(photo_like(render("01_alfa_ok.pdf")).filter(ImageFilter.GaussianBlur(6)), "p04_blurry.jpg", quality=60)
    small = photo_like(render("01_alfa_ok.pdf"))
    save(small.resize((small.width // 5, small.height // 5)), "p05_too_small.jpg", quality=50)
    save(photo_like(render("10_injection_visible.pdf"), angle=0.5, seed=3), "p06_injection.jpg")
    print(f"-> {OUT}: {len(list(OUT.glob('*.jpg')))} фото")


if __name__ == "__main__":
    main()
