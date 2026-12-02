# Запуск всего стенда в трёх окнах PowerShell: банк :8001, агент :8000, фронт :5173
$root = Split-Path -Parent $PSScriptRoot
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root'; .\.venv\Scripts\python -m uvicorn bank.main:app --port 8001"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root'; .\.venv\Scripts\python -m uvicorn agent.main:app --port 8000"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\web'; npm run dev"
Start-Sleep -Seconds 3
Start-Process "http://127.0.0.1:5173"
