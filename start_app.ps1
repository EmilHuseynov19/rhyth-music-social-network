# Rhyth - start script (Windows PowerShell)
# Creates a virtual environment in .\venv on first run, installs requirements, then starts the app.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .env)) {
    Write-Host "No .env file found. Copy .env.example to .env and fill in SECRET_KEY and DATABASE_URL first."
    exit 1
}

if (-not (Test-Path venv)) {
    Write-Host "Creating virtual environment in .\venv ..."
    python -m venv venv
    & .\venv\Scripts\pip.exe install -r requirements.txt
}

Write-Host "Starting Rhyth (port from .env, default 5000). Press Ctrl+C to stop."
& .\venv\Scripts\python.exe app.py
