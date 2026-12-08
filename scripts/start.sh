#!/usr/bin/env bash
# Запускає сайт статистики локально і відкриває його в інтернет через ngrok.
#   ./scripts/start.sh            сервер + ngrok
#   ./scripts/start.sh --local    тільки сервер (http://127.0.0.1:PORT)
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ]; then
  echo "Створюю віртуальне середовище .venv"
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt

# Значення з .env читає Python (bash ламається на JSON у GSC_CREDENTIALS_JSON)
env_get() { .venv/bin/python -c "import os; from dotenv import dotenv_values; print(os.environ.get('$1') or dotenv_values('.env').get('$1') or '')"; }
PORT="$(env_get PORT)"; PORT="${PORT:-8077}"
NGROK_DOMAIN="$(env_get NGROK_DOMAIN)"

if [ -z "$(env_get ADMIN_PASSWORD)" ]; then
  echo "Увага: ADMIN_PASSWORD у .env не задано, тож сторінка керування буде вимкнена." >&2
fi

.venv/bin/python main.py serve --port "$PORT" &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT INT TERM

# Не даємо Mac заснути, поки працює сервер (інакше сайт і щоденний збір недоступні)
if command -v caffeinate >/dev/null; then
  caffeinate -is -w "$SERVER_PID" &
fi

for _ in $(seq 1 30); do
  curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
  sleep 1
done
echo "Сайт локально: http://127.0.0.1:$PORT  (керування: /admin)"

if [ "${1:-}" = "--local" ]; then
  wait "$SERVER_PID"
  exit
fi

if ! command -v ngrok >/dev/null; then
  echo "ngrok не встановлено: brew install ngrok (див. SETUP.md, розділ 2)" >&2
  exit 1
fi

NGROK_ARGS=(http "$PORT")
if [ -n "$NGROK_DOMAIN" ]; then
  NGROK_ARGS+=(--url "https://$NGROK_DOMAIN")
  echo "Публічна адреса: https://$NGROK_DOMAIN"
else
  echo "NGROK_DOMAIN не задано: ngrok видасть випадкову адресу, яка змінюватиметься після кожного перезапуску." >&2
fi
# Без терміналу (launchd) ngrok пише журнал у stdout замість інтерактивного екрана
[ -t 1 ] || NGROK_ARGS+=(--log stdout)

ngrok "${NGROK_ARGS[@]}"
