@echo off
cd /d "%~dp0"
if not exist .venv (
    python -m venv .venv
)
call .venv\Scripts\activate.bat
pip install -r requirements.txt
echo.
echo Адрес для приложения: http://ВАШ_IP:8000  (узнать IP: команда ipconfig, строка IPv4)
python -m uvicorn main:app --host 0.0.0.0 --port 8000
pause
