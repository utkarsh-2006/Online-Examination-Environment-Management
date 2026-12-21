# Regenerates the test fixtures and runs every one of them through the extraction pipeline.
# Output is written to logs\fixtures-report.txt and logs\fixtures-summary.json
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
New-Item -ItemType Directory -Force (Join-Path $root 'logs') | Out-Null
$env:PYTHONIOENCODING = 'utf-8'
& $py (Join-Path $root 'fixtures\make_fixtures.py')
$files = Get-ChildItem (Join-Path $root 'fixtures\generated') -File | Where-Object { $_.Extension -ne '.json' } | ForEach-Object { $_.FullName }
& $py (Join-Path $root 'backend\inspect_import.py') @files --show 30 --json (Join-Path $root 'logs\fixtures-summary.json') *> (Join-Path $root 'logs\fixtures-report.txt')
Write-Host "Done. See logs\fixtures-report.txt"
