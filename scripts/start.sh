#!/usr/bin/env bash
# Запускає сайт статистики: локальна мережа + публічний тунель ngrok (Python-бібліотека).
#   ./scripts/start.sh            сервер + ngrok
#   ./scripts/start.sh --local    без ngrok (лише цей комп'ютер і локальна мережа)
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ]; then
  echo "Створюю віртуальне середовище .venv"
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
# Chromium для пошуку згадок у Facebook і TikTok (завантажується один раз, ~100 МБ)
.venv/bin/python -m playwright install chromium >/dev/null 2>&1 \
  || echo "Увага: не вдалося встановити Chromium для Playwright; Facebook і TikTok буде пропущено" >&2

ARGS=(serve)
[ "${1:-}" = "--local" ] && ARGS+=(--no-ngrok)

.venv/bin/python main.py "${ARGS[@]}" &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT INT TERM

# Не даємо Mac заснути, поки працює сервер (інакше сайт і щоденний збір недоступні)
if command -v caffeinate >/dev/null; then
  caffeinate -is -w "$SERVER_PID" &
fi

# Адреси (ngrok, локальна мережа, цей комп'ютер) сервер пише в журнал при старті
wait "$SERVER_PID"
