@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Criando ambiente virtual Python...
    python -m venv .venv
    .venv\Scripts\pip install -r requirements.txt
)

echo Iniciando Controle Financeiro Local em http://127.0.0.1:5000 ...
start "" http://127.0.0.1:5000
.venv\Scripts\python.exe app.py
pause
