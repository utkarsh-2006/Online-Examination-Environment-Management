# Starts the demo at http://127.0.0.1:8765
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
& (Join-Path $root '.venv\Scripts\python.exe') -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8765
