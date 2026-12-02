#!/usr/bin/env bash
# Запуск агента на сервере в tmux: переживает отключение SSH.
#   bash scripts/run_server.sh          — запустить (или подключиться, если уже запущен)
#   bash scripts/run_server.sh stop     — остановить
#   bash scripts/run_server.sh logs     — последние строки логов
# Сервисы слушают только 127.0.0.1 — наружу ничего не открыто. Смотреть демо с ноутбука через SSH-туннель.
set -euo pipefail
cd "$(dirname "$0")/.."
SESSION=vadarod

case "${1:-start}" in
  stop)
    tmux has-session -t "$SESSION" 2>/dev/null && tmux send-keys -t "$SESSION" C-c && sleep 3 \
      && tmux kill-session -t "$SESSION" 2>/dev/null || true
    echo "Остановлено."; exit 0 ;;
  logs)
    tail -n 40 logs/agent.log logs/bank.log 2>/dev/null; exit 0 ;;
esac

[ -x .venv/bin/python ] || { echo "Сначала подготовьте сервер: bash scripts/server_setup.sh"; exit 1; }
IP="$(curl -s -m 3 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
cat <<EOF

  Открыть демо на ноутбуке:
    1) в терминале ноутбука:  ssh -L 8000:127.0.0.1:8000 $(whoami)@${IP:-<IP-сервера>}
    2) в браузере:            http://127.0.0.1:8000

  Отключиться от экрана, оставив агента работать: Ctrl+B, затем D.  Вернуться: bash scripts/run_server.sh

EOF
if tmux has-session -t "$SESSION" 2>/dev/null; then
  exec tmux attach -t "$SESSION"
fi
exec tmux new-session -s "$SESSION" "LAUNCHER_NO_BROWSER=1 PYTHONIOENCODING=utf-8 .venv/bin/python launcher.py; read -p 'Нажмите Enter, чтобы закрыть…'"
