import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _env(name: str, default: str) -> str:
    v = os.getenv(name)
    return v if v not in (None, "") else default


# local — локальная модель через OpenAI-совместимый сервер (Ollama / llama-server), mock — сценарии без модели.
# Облачные модели не поддерживаются: ТЗ п. 5.1.2 запрещает отправлять банковские данные в публичные LLM.
LLM_MODE = _env("LLM_MODE", "local")

BANK_BASE_URL = _env("BANK_BASE_URL", "http://127.0.0.1:8001")
BANK_TOKEN = _env("BANK_TOKEN", "demo-token")
DEFAULT_CLIENT_ID = int(_env("DEFAULT_CLIENT_ID", "2000000020"))
CUSTOMER_CREATOR_ID = int(_env("CUSTOMER_CREATOR_ID", "30700047"))
MAX_STEPS = int(_env("AGENT_MAX_STEPS", "10"))
TOOL_RESULT_MAX_ITEMS = 30

# Локальная модель (OpenAI-совместимый сервер: Ollama по умолчанию)
LOCAL_BASE_URL = _env("LOCAL_BASE_URL", "http://127.0.0.1:11434/v1")
LOCAL_MODEL = _env("LOCAL_MODEL", "qwen3:4b-instruct")  # без режима «размышлений»: в 30–50 раз быстрее
LOCAL_NUM_CTX = int(_env("LOCAL_NUM_CTX", "12288"))  # 12k влезает в 4 ГБ VRAM; на сервере с GPU 24 ГБ — 32768
LOCAL_API_KEY = _env("LOCAL_API_KEY", "")
LOCAL_TIMEOUT = float(_env("LOCAL_TIMEOUT", "180"))
LOCAL_MAX_TOKENS = int(_env("LOCAL_MAX_TOKENS", "1024"))
LOCAL_NO_THINK = _env("LOCAL_NO_THINK", "1") == "1"  # Qwen3: выключить «размышления» ради скорости

# Голосовой ввод: локальная модель распознавания речи (путь к папке faster-whisper или имя: small/medium)
WHISPER_MODEL = _env("WHISPER_MODEL", "")  # пусто → models/whisper-small, если есть, иначе скачать «small»
