#!/bin/bash
# 📱 Telegram botni ulash — ikki marta bosing
cd "$(dirname "$0")" || exit 1
[ -x .venv/bin/python ] || { echo "Avval start.command ni ishga tushiring."; read -r -p "Enter…"; exit 1; }
if .venv/bin/python telegram_setup.py; then
  echo; NO_OPEN=1 ./start.command && open "http://127.0.0.1:${PORT:-8000}/#/settings/account"
fi
echo; read -r -p "Yopish uchun Enter bosing…"
