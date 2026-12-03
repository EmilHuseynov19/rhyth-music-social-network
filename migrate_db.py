"""
Database migration script to add vibe flow columns to Track model
Run this before deploying the updated app
"""
import os
import sys
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()

# Avoid UnicodeEncodeError when printing emoji on consoles that can't show them (e.g. Windows).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

# Get database URL
DATABASE_URL = os.environ.get("DATABASE_URL")
if DATABASE_URL and DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

if not DATABASE_URL:
    sys.exit("DATABASE_URL is not set. Copy .env.example to .env and set it first.")

print(f"Connecting to database...")
engine = create_engine(DATABASE_URL)

# Migration queries
migrations = [
    "ALTER TABLE tracks ADD COLUMN IF NOT EXISTS energy_level INTEGER;",
    "ALTER TABLE tracks ADD COLUMN IF NOT EXISTS tempo VARCHAR(20);",
    "ALTER TABLE tracks ADD COLUMN IF NOT EXISTS mood VARCHAR(50);"
]

try:
    with engine.connect() as conn:
        for migration in migrations:
            print(f"Running: {migration}")
            conn.execute(text(migration))
            conn.commit()
        print("✅ Migration completed successfully!")
except Exception as e:
    print(f"❌ Migration failed: {e}")
    print("\nIf this is a fresh database, you can simply run:")
    print("  flask init-db")
    print("or")
    print("  python app.py")
    print("\nThis will create all tables with the new schema.")
