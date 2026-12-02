"""Запуск всего проекта одной командой (из него собирается «Запуск.exe»).

1. Проверяет окружение: .venv (если нет — создаёт и ставит зависимости), собранный фронт (если нет — собирает).
2. Если в .env LLM_MODE=local — поднимает Ollama и при необходимости скачивает модель.
3. Запускает банк (:8001) и агента (:8000, он же раздаёт фронт), ждёт готовности, открывает браузер.
4. Закрытие окна / Ctrl+C — останавливает всё. Логи сервисов: logs/bank.log, logs/agent.log.

Только стандартная библиотека Python — exe получается маленьким.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

if getattr(sys, "frozen", False):          # запущен как exe → проект рядом с exe
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent

VENV_PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
LOGS = ROOT / "logs"
BANK_PORT, AGENT_PORT, OLLAMA_URL = 8001, 8000, "http://127.0.0.1:11434"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW
procs: list[subprocess.Popen] = []


def say(msg: str, kind: str = "·"):
    print(f" {kind} {msg}", flush=True)


def fail(msg: str):
    say(msg, "✖")
    if sys.stdin and sys.stdin.isatty():  # на сервере без терминала (nohup, systemd) не ждём Enter
        try:
            input("\nНажмите Enter, чтобы закрыть…")
        except EOFError:
            pass
    sys.exit(1)


def read_env() -> dict:
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def port_busy(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def http_ok(url: str, timeout: float = 2) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def wait_for(url: str, name: str, seconds: int = 60):
    for _ in range(seconds * 2):
        if http_ok(url):
            return
        if any(p.poll() is not None for p in procs):
            fail(f"{name} не запустился — смотрите logs/{name}.log")
        time.sleep(0.5)
    fail(f"{name} не ответил за {seconds} с — смотрите logs/{name}.log")


def run(cmd: list, **kw) -> int:
    return subprocess.call(cmd, cwd=ROOT, **kw)


def ensure_venv():
    if VENV_PY.exists():
        return
    say("Первый запуск: создаю окружение Python и ставлю зависимости (несколько минут)…")
    py = shutil.which("py") or shutil.which("python") or shutil.which("python3")
    if not py:
        fail("Не найден Python 3.11+. Установите его с python.org и запустите снова.")
    args = [py, "-3", "-m", "venv", ".venv"] if py.endswith(("py", "py.exe")) else [py, "-m", "venv", ".venv"]
    if run(args) != 0 or run([str(VENV_PY), "-m", "pip", "install", "-q", "-r", "requirements.txt"]) != 0:
        fail("Не удалось установить зависимости Python (см. вывод выше).")


def ensure_frontend():
    if (ROOT / "web" / "dist" / "index.html").exists():
        return
    npm = shutil.which("npm")
    if not npm:
        fail("Нет собранного интерфейса (web/dist) и не найден Node.js. Установите Node.js или скопируйте web/dist.")
    say("Собираю интерфейс (один раз)…")
    web = ROOT / "web"
    if not (web / "node_modules").exists() and subprocess.call([npm, "install", "--no-audit", "--no-fund"], cwd=web, shell=os.name == "nt") != 0:
        fail("npm install не удался.")
    if subprocess.call([npm, "run", "build"], cwd=web, shell=os.name == "nt") != 0:
        fail("Сборка интерфейса не удалась.")


def ensure_models():
    """Языки Tesseract (фото счетов) и Whisper (голос) — в git их нет. Скачиваются один раз, дальше проверяются.
    Модель Qwen качает ensure_ollama. Без интернета не падаем: работает всё, кроме фото и голоса."""
    if run([str(VENV_PY), "-m", "scripts.download_models", "--check", "--no-ollama"],
           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
        return
    say("Скачиваю модели для фото счетов и голоса (один раз, ~0,5 ГБ)…")
    if run([str(VENV_PY), "-m", "scripts.download_models", "--no-ollama"]) != 0:
        say("Модели скачать не удалось (нет интернета?). Агент запустится, но распознавание фото и голоса "
            "может не работать. Повторить: python -m scripts.download_models (из папки проекта, в .venv)", "!")


def ensure_ollama(model: str):
    if http_ok(f"{OLLAMA_URL}/api/tags"):
        if os.name == "nt":
            say("Ollama уже запущена (например, из трея) — экономия видеопамяти (flash attention, сжатый KV-кэш) "
                "в ней может быть выключена. Если ответы медленные: закройте Ollama в трее и запустите проект снова.", "!")
        else:
            say("Ollama работает как служба (настройки — scripts/server_setup.sh)", "✔")
    else:
        exe = shutil.which("ollama") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe")
        if not Path(exe).exists() and not shutil.which("ollama"):
            fail("LLM_MODE=local, но Ollama не установлена. Установите: winget install Ollama.Ollama")
        say("Запускаю Ollama…")
        # flash attention + сжатый KV-кэш: окно 12k помещается в 4 ГБ видеопамяти вместе с Qwen3-4B
        env = {**os.environ, "OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0"}
        log = open(LOGS / "ollama.log", "a", encoding="utf-8")
        procs.append(subprocess.Popen([exe, "serve"], stdout=log, stderr=subprocess.STDOUT, env=env,
                                      creationflags=NO_WINDOW))
        wait_for(f"{OLLAMA_URL}/api/tags", "ollama", 30)
    exe = shutil.which("ollama") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe")

    def have(name: str) -> bool:
        tags = http_ok(f"{OLLAMA_URL}/api/tags") or {}
        names = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
        return name in names or f"{name}:latest" in names

    if not have(model):
        say(f"Скачиваю модель {model} (один раз, несколько ГБ)…")
        if subprocess.call([exe, "pull", model]) != 0:
            fail(f"Не удалось скачать модель {model}.")
    # Производная модель с окном контекста под агента: OpenAI-совместимый API Ollama не принимает num_ctx в запросе
    ctx = os.environ.get("LOCAL_NUM_CTX") or read_env().get("LOCAL_NUM_CTX", "12288")
    agent_model = "vadarod-agent-" + model.replace(":", "-").replace("/", "-")
    modelfile = LOGS / "Modelfile.agent"
    # LOCAL_NUM_GPU=99 — все слои на видеокарту. Ollama по умолчанию оставляет ~1 ГБ запаса и на 4 ГБ кладёт треть
    # модели на процессор (ответы в разы медленнее). По умолчанию — авто: на чужой машине принудительно не грузим.
    num_gpu = (os.environ.get("LOCAL_NUM_GPU") or read_env().get("LOCAL_NUM_GPU", "")).strip()
    modelfile.write_text(f"FROM {model}\nPARAMETER num_ctx {ctx}\nPARAMETER temperature 0\n"
                         + (f"PARAMETER num_gpu {num_gpu}\n" if num_gpu else ""), encoding="utf-8")
    if subprocess.call([exe, "create", agent_model, "-f", str(modelfile)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.STDOUT) != 0:
        fail(f"Не удалось подготовить модель {agent_model} (ollama create).")
    os.environ["LOCAL_MODEL"] = agent_model  # агент возьмёт её вместо базовой (переменная процесса важнее .env)
    say(f"Модель {model} готова (окно контекста {ctx}, как «{agent_model}»)", "✔")


LLAMA_PORT = 8080


def ensure_llama_server(env: dict):
    """Запасной движок: llama.cpp (llama-server). Нужен для моделей, чей шаблон чата Ollama не понимает
    (свой формат вызова функций): llama-server исполняет родной Jinja-шаблон из GGUF и
    отдаёт тот же OpenAI-совместимый API, так что агент не меняется. Настройки в .env:
      LOCAL_BACKEND=llama · LLAMA_MODEL=путь к .gguf · LLAMA_SERVER=путь к llama-server (по умолчанию
      models/llama.cpp/bin) · LLAMA_DEVICE=Vulkan1 (если видеокарт несколько: llama-server --list-devices)."""
    get = lambda k, d="": (os.environ.get(k) or env.get(k, d)).strip()  # noqa: E731
    exe = get("LLAMA_SERVER") or str(ROOT / "models" / "llama.cpp" / "bin" /
                                     ("llama-server.exe" if os.name == "nt" else "llama-server"))
    model = get("LLAMA_MODEL")
    if not Path(exe).exists() and not get("LLAMA_SERVER"):
        say("Скачиваю llama-server (один раз, ~40 МБ)…")
        run([str(VENV_PY), "-m", "scripts.download_models", "--only", "llama", "--no-ollama"])
    if not Path(exe).exists():
        fail(f"LOCAL_BACKEND=llama, но не найден llama-server: {exe}")
    if not model or not Path(model).exists():
        fail(f"LOCAL_BACKEND=llama: укажите в .env LLAMA_MODEL — путь к файлу модели .gguf (сейчас: «{model}»)")
    if port_busy(LLAMA_PORT):
        fail(f"Порт {LLAMA_PORT} занят — llama-server уже запущен? Закройте его.")
    ctx = get("LOCAL_NUM_CTX", "12288")
    args = [exe, "-m", model, "-c", ctx, "--host", "127.0.0.1", "--port", str(LLAMA_PORT), "--jinja",
            "-fa", "auto", "-ctk", "q8_0", "-ctv", "q8_0", "--no-webui"]
    if get("LOCAL_NUM_GPU"):
        args += ["-ngl", get("LOCAL_NUM_GPU")]
    if get("LLAMA_DEVICE"):
        args += ["--device", get("LLAMA_DEVICE")]
    say(f"Запускаю llama-server с {Path(model).name} (окно {ctx})…")
    log = open(LOGS / "llama.log", "a", encoding="utf-8")
    procs.append(subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW))
    wait_for(f"http://127.0.0.1:{LLAMA_PORT}/health", "llama", 300)  # загрузка модели в видеопамять — до минут
    os.environ["LOCAL_BASE_URL"] = f"http://127.0.0.1:{LLAMA_PORT}/v1"
    os.environ["LOCAL_MODEL"] = Path(model).stem
    say(f"Модель {Path(model).stem} готова (llama.cpp)", "✔")


def start(name: str, module: str, port: int):
    if port_busy(port):
        fail(f"Порт {port} занят — возможно, проект уже запущен. Закройте другое окно запуска.")
    log = open(LOGS / f"{name}.log", "a", encoding="utf-8")
    p = subprocess.Popen([str(VENV_PY), "-m", "uvicorn", module, "--host", "127.0.0.1", "--port", str(port)],
                         cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    procs.append(p)


def stop_all(*_):
    for p in procs:
        if p.poll() is None:
            if os.name == "nt":
                subprocess.call(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
            else:
                p.terminate()
    procs.clear()


def main():
    if os.name == "nt":
        os.system("")  # включить ANSI/UTF-8 вывод в консоли
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    print("\n  AI-агент бизнес-банка — запуск\n")
    LOGS.mkdir(exist_ok=True)
    env = read_env()
    mode = env.get("LLM_MODE", "local")

    ensure_venv()
    ensure_frontend()
    ensure_models()
    if mode == "local" and (os.environ.get("LOCAL_BACKEND") or env.get("LOCAL_BACKEND", "ollama")) == "llama":
        ensure_llama_server(env)
    elif mode == "local":  # переменная окружения важнее .env — так можно проверить другую модель, не трогая файл
        ensure_ollama(os.environ.get("LOCAL_MODEL") or env.get("LOCAL_MODEL", "qwen3:4b-instruct"))
    elif mode == "mock":
        say("LLM_MODE=mock — демо-сценарии без модели")
    else:
        fail(f"LLM_MODE={mode} не поддерживается: в .env укажите local (локальная модель) или mock.")

    say("Запускаю банк (порт 8001)…")
    start("bank", "bank.main:app", BANK_PORT)
    wait_for(f"http://127.0.0.1:{BANK_PORT}/health", "bank")
    say("Запускаю агента (порт 8000)…")
    start("agent", "agent.main:app", AGENT_PORT)
    wait_for(f"http://127.0.0.1:{AGENT_PORT}/api/health", "agent")

    url = f"http://127.0.0.1:{AGENT_PORT}/"
    say(f"Готово: {url}", "✔")
    say("Swagger банка: http://127.0.0.1:8001/docs")
    say("Логи: logs/bank.log, logs/agent.log, журнал аудита: logs/audit-*.jsonl")
    print("\n  Не закрывайте это окно. Чтобы остановить всё — закройте окно или нажмите Ctrl+C.\n")
    if not os.environ.get("LAUNCHER_NO_BROWSER"):
        webbrowser.open(url)

    try:
        while True:
            time.sleep(1)
            dead = [p for p in procs if p.poll() is not None]
            if dead:
                fail("Один из сервисов остановился — смотрите logs/*.log")
    except KeyboardInterrupt:
        pass
    finally:
        stop_all()
        say("Остановлено.")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop_all)
    if os.name == "nt":
        # закрытие окна консоли → корректно гасим дочерние процессы
        try:
            import ctypes
            handler_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
            _h = handler_type(lambda _ev: (stop_all(), True)[1])
            ctypes.windll.kernel32.SetConsoleCtrlHandler(_h, True)
        except Exception:  # noqa: BLE001
            pass
    try:
        main()
    finally:
        stop_all()
