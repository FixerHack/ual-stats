#!/usr/bin/env bash
# Fallback, коли GitHub Actions отримує 429 від Google Trends:
# збір з вашого IP + push. Push у docs/ запускає деплой Pages.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q -r requirements.txt

set +e
python main.py "$@"
code=$?
set -e
if [ "$code" -eq 1 ]; then
  echo "Звіт не згенеровано, нічого не пушу" >&2
  exit 1
fi

git add data docs
if git diff --cached --quiet; then
  echo "Змін немає"
else
  git commit -m "chore(data): local update $(TZ=Europe/Kyiv date +'%Y-%m-%d %H:%M')"
  git pull --rebase
  git push
fi
exit "$code"
