# Runs the automated test suite; output also saved to logs\pytest.txt
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force (Join-Path $root 'logs') | Out-Null
$env:PYTHONIOENCODING = 'utf-8'
& (Join-Path $root '.venv\Scripts\python.exe') -m pytest tests -p no:cacheprovider -rA --durations=8 2>&1 | Tee-Object -FilePath (Join-Path $root 'logs\pytest.txt')
