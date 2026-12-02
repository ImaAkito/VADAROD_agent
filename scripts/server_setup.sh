#!/usr/bin/env bash
# Разовая подготовка GPU-сервера под защиту: Ubuntu 22.04/24.04 + видеокарта NVIDIA.
#   bash scripts/server_setup.sh            — модель из .env (по умолчанию qwen3:4b-instruct)
#   MODEL=qwen3:14b bash scripts/server_setup.sh   — другая модель
# Что делает: проверяет драйвер, ставит Python/Tesseract/tmux, ставит Ollama как службу с экономией видеопамяти,
# создаёт окружение Python, пишет настройки сервера в .env, скачивает модель. Повторный запуск безопасен.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
step() { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m✖ %s\033[0m\n' "$*"; exit 1; }

step "1/6 Видеокарта"
command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1 \
  || die "Драйвер NVIDIA не найден. Пересоздайте сервер из образа с драйверами/CUDA или поставьте: sudo ubuntu-drivers install"
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader

step "2/6 Системные пакеты (Python, Tesseract для фото счетов, tmux)"
$SUDO apt-get update -qq
$SUDO apt-get install -y -qq python3 python3-venv python3-pip tesseract-ocr tmux curl ca-certificates >/dev/null
PY=python3
for v in python3.12 python3.11; do command -v "$v" >/dev/null && { PY="$v"; break; }; done
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "Нужен Python 3.11+ (на Ubuntu 22.04 по умолчанию 3.10) — ставлю 3.11 из deadsnakes"
  $SUDO apt-get install -y -qq software-properties-common >/dev/null
  $SUDO add-apt-repository -y ppa:deadsnakes/ppa >/dev/null
  $SUDO apt-get update -qq && $SUDO apt-get install -y -qq python3.11 python3.11-venv >/dev/null
  PY=python3.11
fi
echo "Python: $("$PY" --version)"

step "3/6 Ollama (служба systemd, flash attention + сжатый KV-кэш)"
if ! command -v ollama >/dev/null; then
  curl -fsSL https://ollama.com/install.sh | sh
fi
$SUDO mkdir -p /etc/systemd/system/ollama.service.d
printf '[Service]\nEnvironment="OLLAMA_FLASH_ATTENTION=1"\nEnvironment="OLLAMA_KV_CACHE_TYPE=q8_0"\n' \
  | $SUDO tee /etc/systemd/system/ollama.service.d/vadarod.conf >/dev/null
$SUDO systemctl daemon-reload
$SUDO systemctl enable --now ollama >/dev/null 2>&1 || true
$SUDO systemctl restart ollama
for _ in $(seq 1 30); do curl -s -m 2 http://127.0.0.1:11434/api/tags >/dev/null && break; sleep 1; done
curl -s -m 2 http://127.0.0.1:11434/api/tags >/dev/null || die "Ollama не отвечает: journalctl -u ollama -n 50"

step "4/6 Окружение Python"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements.txt

step "5/6 Настройки сервера в .env"
[ -f .env ] || cp .env.example .env
set_env() {  # set_env KEY VALUE — заменить или дописать строку KEY=VALUE
  if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi
}
set_env LLM_MODE local
set_env LOCAL_NUM_CTX "${NUM_CTX:-32768}"   # большая видеокарта: агент помнит длинный разговор и большие документы
set_env LOCAL_NUM_GPU 99                     # все слои модели на видеокарте
[ -n "${MODEL:-}" ] && set_env LOCAL_MODEL "$MODEL"
grep -E '^(LLM_MODE|LOCAL_MODEL|LOCAL_NUM_CTX|LOCAL_NUM_GPU)=' .env

step "6/6 Модели (Qwen через Ollama, языки Tesseract, Whisper; проверка контрольных сумм)"
.venv/bin/python -m scripts.download_models

printf '\n\033[1;32m✔ Сервер готов.\033[0m Запуск:  bash scripts/run_server.sh\n'
