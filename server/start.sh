#!/usr/bin/env bash
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
echo "Адрес для приложения: http://<IP компьютера>:8000"
python -m uvicorn main:app --host 0.0.0.0 --port 8000
