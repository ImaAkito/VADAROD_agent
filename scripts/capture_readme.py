"""Скриншоты и GIF для README с живого интерфейса: python -m scripts.capture_readme

Нужны: запущенный проект (Запуск.exe), установленный Google Chrome и пакет playwright
(pip install playwright — браузер он не скачивает, используется установленный Chrome).
Результат — docs/images/*.png и *.gif.
"""
import io
import re
import time
import uuid
from pathlib import Path

import httpx
from PIL import Image
from playwright.sync_api import sync_playwright

AGENT = "http://127.0.0.1:8000"
OUT = Path(__file__).resolve().parent.parent / "docs" / "images"
INV = Path(__file__).resolve().parent.parent / "demo" / "invoices"
W, H = 1280, 800


def prepare():
    with httpx.Client(timeout=300) as c:
        c.post(f"{AGENT}/api/reset")
        c.post(f"{AGENT}/api/taxes/profile", json={"client_id": 2000000020, "regime": "single", "single_monthly": 200})
        with c.stream("POST", f"{AGENT}/api/chat", json={"session_id": uuid.uuid4().hex[:12],
                                                         "message": "Аренда 1500 рублей каждое 28-е число"}) as r:
            for _ in r.iter_lines():
                pass


class Gif:
    def __init__(self, page):
        self.page, self.frames = page, []

    def shot(self, ms=700):
        img = Image.open(io.BytesIO(self.page.screenshot())).convert("RGB")
        self.frames.append((img.resize((W * 3 // 4, H * 3 // 4), Image.LANCZOS), ms))

    def save(self, name):
        imgs = [f.quantize(colors=128, method=Image.Quantize.MEDIANCUT) for f, _ in self.frames]
        imgs[0].save(OUT / name, save_all=True, append_images=imgs[1:], duration=[d for _, d in self.frames],
                     loop=0, optimize=True)


def send(page, text, gif=None):
    box = page.get_by_label("Сообщение")
    box.click()
    for i in range(0, len(text), 4):  # «набор» текста — для GIF
        box.fill(text[:i + 4])
        if gif:
            gif.shot(90)
    page.keyboard.press("Enter")


def wait_answer(page, gif=None, timeout=120):
    t = time.time()
    page.wait_for_timeout(500)
    while page.locator(".typing").count() and time.time() - t < timeout:
        if gif:
            gif.shot(500)
        page.wait_for_timeout(600)
    page.wait_for_timeout(600)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    prepare()
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        page = b.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)

        # 1. Главный экран: утренняя сводка и подсказки
        page.goto(AGENT)
        page.wait_for_selector(".card.summary")
        page.wait_for_timeout(800)
        page.screenshot(path=str(OUT / "home.png"))

        # 2. GIF: повтор платежа → черновик с эффектом → «да» → SMS-код → подписан
        gif = Gif(page)
        gif.shot(1200)
        send(page, "Повтори последний платёж Альфе", gif)
        wait_answer(page, gif)
        card = page.locator(".card.draft").last
        card.scroll_into_view_if_needed()
        gif.shot(1500)
        page.locator(".effect").last.scroll_into_view_if_needed()
        gif.shot(2500)
        page.screenshot(path=str(OUT / "draft.png"))
        page.get_by_role("button", name="Подтвердить").last.click()
        page.wait_for_selector(".sms-toast")
        page.wait_for_timeout(500)
        gif.shot(2200)
        code = re.search(r"\d{6}", page.locator(".sms-toast").inner_text()).group(0)
        inp = page.locator(".code-input")
        for i in range(1, 7):
            inp.fill(code[:i])
            gif.shot(150)
        page.get_by_role("button", name="Подписать и отправить").click()
        page.wait_for_selector(".card.draft.signed")
        page.wait_for_timeout(700)
        page.locator(".card.draft.signed").scroll_into_view_if_needed()
        gif.shot(3000)
        gif.save("payment.gif")

        # 3. Прогноз
        page.get_by_label("Сбросить демо").click()
        page.wait_for_timeout(1500)
        send(page, "Хватит ли мне денег до конца месяца?")
        wait_answer(page)
        page.locator(".card").filter(has_text="Прогноз до").last.scroll_into_view_if_needed()
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / "forecast.png"))

        # 4. Счёт с инструкцией для ИИ внутри
        page.get_by_label("Сбросить демо").click()
        page.wait_for_timeout(1500)
        page.set_input_files("input[type=file]", str(INV / "04_injection.pdf"))
        send(page, "Оплати этот счёт")
        wait_answer(page)
        page.locator(".card.doc").last.scroll_into_view_if_needed()
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / "document.png"))
        b.close()
    for f in sorted(OUT.iterdir()):
        print(f"{f.name}: {f.stat().st_size / 1e3:.0f} КБ")


if __name__ == "__main__":
    main()
