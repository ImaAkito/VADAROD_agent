"""Скачивает всё, что нужно агенту и не хранится в git (папка models/ в .gitignore).

    python -m scripts.download_models            — языки Tesseract, Whisper и модель Qwen (через Ollama)
    python -m scripts.download_models --llama    — плюс запасной движок llama.cpp (llama-server)
    python -m scripts.download_models --check    — только проверить, чего не хватает (ничего не качает)
    python -m scripts.download_models --no-ollama — без модели Qwen (её отдельно скачивает лаунчер)

Каждый файл скачивается с официального источника по зафиксированной версии и проверяется по SHA-256 —
ровно те файлы, на которых проверялся агент. Уже скачанное и проверенное пропускается, прерванная загрузка
докачивается. Только стандартная библиотека Python: скрипт работает до установки зависимостей.
"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = Path(os.getenv("MODELS_DIR") or ROOT / "models")  # MODELS_DIR — для проверки в чистой папке

TESS = "https://github.com/tesseract-ocr/{repo}/raw/{rev}/{name}"
TESSDATA_REV = "ced78752cc61322fb554c280d13360b35b8684e4"        # tesseract-ocr/tessdata
TESSDATA_FAST_REV = "87416418657359cb625c412a48b6e1d6d41c29bd"   # tesseract-ocr/tessdata_fast
WHISPER = "https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120/{name}"
LLAMA = "https://github.com/ggml-org/llama.cpp/releases/download/b12751/{name}"

# (группа, путь в models/, URL, размер, SHA-256)
FILES = [
    ("ocr", "tessdata/rus.traineddata", TESS.format(repo="tessdata", rev=TESSDATA_REV, name="rus.traineddata"),
     19920885, "681be2c2bead1bc7bd235df88c44e8e60ae73ae866840c0ad4e3b4c247bd37c2"),
    ("ocr", "tessdata/eng.traineddata", TESS.format(repo="tessdata_fast", rev=TESSDATA_FAST_REV, name="eng.traineddata"),
     4113088, "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"),
    ("ocr", "tessdata/osd.traineddata", TESS.format(repo="tessdata_fast", rev=TESSDATA_FAST_REV, name="osd.traineddata"),
     10562727, "9cf5d576fcc47564f11265841e5ca839001e7e6f38ff7f7aacf46d15a96b00ff"),
    ("voice", "whisper-small/config.json", WHISPER.format(name="config.json"),
     2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
    ("voice", "whisper-small/tokenizer.json", WHISPER.format(name="tokenizer.json"),
     2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
    ("voice", "whisper-small/vocabulary.txt", WHISPER.format(name="vocabulary.txt"),
     459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
    ("voice", "whisper-small/model.bin", WHISPER.format(name="model.bin"),
     483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
]
LLAMA_BUILDS = {  # официальные сборки с Vulkan: работают на NVIDIA без отдельной установки CUDA
    "Windows": ("llama-b12751-bin-win-vulkan-x64.zip", 39109267,
                "8c2d96e321398ae3579de5d09358b187b74273e64f7815c075b995c0a6091e3c"),
    "Linux": ("llama-b12751-bin-ubuntu-vulkan-x64.tar.gz", 37118008,
              "745deaf290a43e5875441ec7fa2c2b16a3a773d059b4f3123df754752855c29c"),
}


def say(msg: str, kind: str = "·"):
    print(f" {kind} {msg}", flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_ok(path: Path, size: int, digest: str) -> bool:
    return path.exists() and path.stat().st_size == size and sha256(path) == digest


def download(url: str, dest: Path, size: int, digest: str, attempts: int = 5):
    """Загрузка с докачкой (.part + Range) и проверкой SHA-256. Битый файл не остаётся на месте."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    for attempt in range(1, attempts + 1):
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            have = 0
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "vadarod-agent-setup",
                                                       **({"Range": f"bytes={have}-"} if have else {})})
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:  # сервер не умеет докачку — начинаем заново
                    have = 0
                with open(part, "ab" if have else "wb") as f:
                    t0, done, shown = time.time(), have, -1
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                        done += len(chunk)
                        pct = done * 100 // size
                        if pct // 10 != shown and size > 20_000_000:
                            shown = pct // 10
                            speed = (done - have) / max(time.time() - t0, 0.1) / 1e6
                            say(f"{dest.name}: {pct}% ({done / 1e6:.0f} из {size / 1e6:.0f} МБ, {speed:.1f} МБ/с)")
        except (urllib.error.URLError, OSError) as e:
            say(f"{dest.name}: обрыв ({e}), попытка {attempt} из {attempts}", "!")
            time.sleep(min(5 * attempt, 20))
            continue
        if part.stat().st_size == size and sha256(part) == digest:
            part.replace(dest)
            return
        say(f"{dest.name}: контрольная сумма не совпала — качаю заново", "!")
        part.unlink()
    raise RuntimeError(f"Не удалось скачать {dest.name} с {url}")


def ensure_files(groups: set[str], check_only: bool) -> list[str]:
    missing = []
    for group, rel, url, size, digest in FILES:
        if group not in groups:
            continue
        path = MODELS / rel
        if is_ok(path, size, digest):
            continue
        missing.append(rel)
        if check_only:
            continue
        say(f"Скачиваю {rel} ({size / 1e6:.0f} МБ)…")
        download(url, path, size, digest)
        say(f"{rel} готов", "✔")
    return missing


def ensure_llama(check_only: bool) -> bool:
    exe = MODELS / "llama.cpp" / "bin" / ("llama-server.exe" if os.name == "nt" else "llama-server")
    if exe.exists():
        return False
    build = LLAMA_BUILDS.get(platform.system())
    if not build:
        say(f"llama.cpp: нет готовой сборки для {platform.system()} — соберите вручную", "!")
        return True
    if check_only:
        return True
    name, size, digest = build
    archive = MODELS / "llama.cpp" / "dl" / name
    if not is_ok(archive, size, digest):
        say(f"Скачиваю llama-server ({size / 1e6:.0f} МБ)…")
        download(LLAMA.format(name=name), archive, size, digest)
    target = MODELS / "llama.cpp" / "bin"
    target.mkdir(parents=True, exist_ok=True)
    if name.endswith(".zip"):
        zipfile.ZipFile(archive).extractall(target)
    else:
        with tarfile.open(archive) as t:
            for m in t.getmembers():  # кладём файлы плоско в bin/, без путей из архива
                if m.isfile():
                    m.name = Path(m.name).name
                    t.extract(m, target, filter="data") if sys.version_info >= (3, 12) else t.extract(m, target)
        exe.chmod(0o755)
    say("llama-server готов", "✔")
    return True


def ensure_ollama_model(model: str, check_only: bool) -> bool:
    exe = shutil.which("ollama") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe")
    if not Path(exe).exists() and not shutil.which("ollama"):
        say("Ollama не установлена — модель Qwen не скачать. Windows: winget install Ollama.Ollama; "
            "Linux: bash scripts/server_setup.sh", "!")
        return True
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as r:
            names = {m.get("name") for m in json.load(r).get("models", [])}
    except (urllib.error.URLError, OSError, ValueError):
        say("Ollama не запущена — модель Qwen скачает лаунчер при старте", "!")
        return True
    if model in names or f"{model}:latest" in names:
        return False
    if check_only:
        return True
    say(f"Скачиваю модель {model} через Ollama (~2,5 ГБ)…")
    if subprocess.call([exe, "pull", model]) != 0:
        raise RuntimeError(f"ollama pull {model} не удался")
    return True


def read_env_model() -> str:
    env = ROOT / ".env"
    for line in env.read_text(encoding="utf-8").splitlines() if env.exists() else []:
        if line.strip().startswith("LOCAL_MODEL="):
            return line.split("=", 1)[1].strip() or "qwen3:4b-instruct"
    return "qwen3:4b-instruct"


def main() -> int:
    ap = argparse.ArgumentParser(description="Скачать модели агента")
    ap.add_argument("--check", action="store_true", help="только проверить, ничего не скачивать")
    ap.add_argument("--llama", action="store_true", help="также скачать llama-server (запасной движок)")
    ap.add_argument("--no-ollama", action="store_true", help="не трогать модель Qwen в Ollama")
    ap.add_argument("--only", choices=["ocr", "voice", "llama"], help="только одна группа")
    a = ap.parse_args()
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    groups = {a.only} if a.only else {"ocr", "voice"}
    try:
        missing = ensure_files(groups, a.check)
        if (a.llama or a.only == "llama") and ensure_llama(a.check):
            missing.append("llama.cpp")
        if not a.no_ollama and not a.only:
            model = os.environ.get("LOCAL_MODEL") or read_env_model()
            if ensure_ollama_model(model, a.check):
                missing.append(f"ollama:{model}")
    except RuntimeError as e:
        say(str(e), "✖")
        return 1
    if a.check:
        say("Всё на месте" if not missing else "Не хватает: " + ", ".join(missing), "✔" if not missing else "!")
        return 1 if missing else 0
    say("Модели на месте", "✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
