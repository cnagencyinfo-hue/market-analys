#!/bin/bash
# Dubbelklicka (Mac). Installerar första gången, startar servern och öppnar Chrome.
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null; then echo "Python 3 saknas – installera från https://www.python.org/downloads/"; read -p "Tryck Enter…"; exit 1; fi
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt || { echo "Installationen misslyckades"; read -p "Tryck Enter…"; exit 1; }
echo "Startar… (stäng det här fönstret för att stoppa)"
python3 -m analyst.server
