#!/usr/bin/env bash
# Rhyth - start script (macOS / Linux)
# Creates a virtual environment in ./venv on first run, installs requirements, then starts the app.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f .env ]; then
    echo "No .env file found. Copy .env.example to .env and fill in SECRET_KEY and DATABASE_URL first."
    exit 1
fi

if [ ! -d venv ]; then
    echo "Creating virtual environment in ./venv ..."
    python3 -m venv venv
    ./venv/bin/pip install -r requirements.txt
fi

echo "Starting Rhyth (port from .env, default 5000). Press Ctrl+C to stop."
./venv/bin/python app.py
