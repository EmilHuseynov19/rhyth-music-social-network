"""
Run Rhyth on your own computer with one command:

    python3 run_local.py        (macOS / Linux)
    python run_local.py         (Windows)

Needs only Python 3.9+ and an internet connection. The first run takes a few minutes:
  1. creates a private Python environment in .venv and installs Rhyth's packages,
  2. starts a built-in PostgreSQL database stored in .localdb (no separate install),
  3. creates a .env file with a random secret key (if you don't have one),
  4. creates the tables and loads lyrics for a few artists, so lyrics search works right away,
  5. starts Rhyth and opens http://127.0.0.1:5050 in your browser.

Later runs skip the setup and start in seconds. Press Ctrl+C to stop; the database stops too.
Your data stays in .localdb between runs. Delete that folder to start fresh.
"""
import os
import secrets
import subprocess
import sys
import threading
import time
import venv
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
VENV_DIR = os.path.join(ROOT, ".venv")
DB_DIR = os.path.join(ROOT, ".localdb")
PORT = os.environ.get("RHYTH_PORT", "5050")  # 5000 is taken by AirPlay on macOS
SEED_ARTISTS = ["Кино", "Ласковый май", "Ирина Аллегрова", "Фристайл", "Queen", "The Beatles"]


def venv_python() -> str:
    if os.name == "nt":
        return os.path.join(VENV_DIR, "Scripts", "python.exe")
    return os.path.join(VENV_DIR, "bin", "python")


def step(msg: str):
    print(f"\n==> {msg}", flush=True)


def ensure_venv_and_reexec():
    """Create .venv with all packages, then restart this script inside it."""
    if os.path.abspath(sys.prefix) == os.path.abspath(VENV_DIR):
        return
    if sys.version_info < (3, 9):
        sys.exit("Rhyth needs Python 3.9 or newer. Install it from https://www.python.org/downloads/")
    py = venv_python()
    marker = os.path.join(VENV_DIR, ".rhyth-installed")
    req = os.path.join(ROOT, "requirements.txt")
    needs_install = not os.path.exists(marker) or os.path.getmtime(req) > os.path.getmtime(marker)
    if not os.path.exists(py):
        step("Creating a private Python environment in .venv (first run only)")
        venv.EnvBuilder(with_pip=True).create(VENV_DIR)
    if needs_install:
        step("Installing Rhyth's packages (first run only, takes a few minutes)")
        subprocess.check_call([py, "-m", "pip", "install", "--upgrade", "pip", "-q"])
        subprocess.check_call([py, "-m", "pip", "install", "-q", "-r", req, "pgserver==0.1.4"])
        open(marker, "w").close()
    child = subprocess.Popen([py, os.path.abspath(__file__)] + sys.argv[1:])
    while True:
        try:
            sys.exit(child.wait())
        except KeyboardInterrupt:
            continue  # Ctrl+C also reaches the child, which shuts Rhyth and the database down


def ensure_env_file():
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        return
    step("Creating .env with a random secret key")
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "# Created by run_local.py. The database address is set automatically on each run.\n"
            f"SECRET_KEY={secrets.token_hex(32)}\n"
            "FLASK_DEBUG=0\n"
            "HOST=127.0.0.1\n"
            f"PORT={PORT}\n"
            "MATCH_INTERVAL_SECONDS=300\n"
            "DISABLE_MATCHER=0\n"
        )


def start_database() -> str:
    import pgserver  # installed into .venv above

    step("Starting the built-in PostgreSQL database (.localdb)")
    # If Rhyth was closed abruptly a moment ago (terminal window closed), the old database
    # may still be shutting down. Wait for it instead of failing.
    for attempt in range(1, 61):  # up to about 2 minutes
        try:
            server = pgserver.get_server(DB_DIR)  # stops automatically when this script exits
            databases = server.psql("SELECT datname FROM pg_database;")
            break
        except Exception:
            if attempt == 60:
                raise
            if attempt == 1:
                print("    The database from the last run is still shutting down, waiting (up to 2 minutes)...", flush=True)
            # pgserver caches the handle per folder; drop it so the next try starts fresh
            from pathlib import Path
            from pgserver.postgres_server import PostgresServer
            PostgresServer._instances.pop(Path(DB_DIR).resolve(), None)
            time.sleep(2)
    if "rhyth_db" not in databases:
        server.psql("CREATE DATABASE rhyth_db;")
    start_database.server = server  # keep a reference so it stays running
    return server.get_uri("rhyth_db")


def flask_cli(env, *args):
    return subprocess.call([sys.executable, "-m", "flask", "--app", "app", *args], cwd=ROOT, env=env)


def main():
    ensure_venv_and_reexec()
    ensure_env_file()
    db_url = start_database()

    env = dict(os.environ, DATABASE_URL=db_url, PORT=PORT, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")

    step("Preparing the database tables")
    if flask_cli(env, "init-db") != 0:
        sys.exit("Could not prepare the database. See the messages above.")

    seeded = os.path.join(DB_DIR, ".rhyth-lyrics-seeded")
    if not os.path.exists(seeded):
        step("Loading lyrics for a few artists so lyrics search works right away (first run only)")
        if flask_cli(env, "lyrics-seed", *SEED_ARTISTS, "--max", "25") == 0:
            open(seeded, "w").close()

    url = f"http://127.0.0.1:{PORT}"
    step(f"Starting Rhyth at {url}  (press Ctrl+C to stop)")
    if not os.environ.get("RHYTH_NO_BROWSER"):
        threading.Thread(target=lambda: (time.sleep(3), webbrowser.open(url)), daemon=True).start()
    try:
        subprocess.call([sys.executable, "app.py"], cwd=ROOT, env=env)
    except KeyboardInterrupt:
        pass
    print("\nRhyth stopped.")


if __name__ == "__main__":
    main()
