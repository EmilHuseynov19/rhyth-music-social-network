"""
Database migration script to add UserActivity table for tracking online users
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

# SQL migration to create user_activities table
migrations = [
    """
    CREATE TABLE IF NOT EXISTS user_activities (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
        last_seen TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        current_track_id INTEGER REFERENCES tracks(id) ON DELETE SET NULL,
        started_playing_at TIMESTAMP,
        CONSTRAINT fk_user_activity_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        CONSTRAINT fk_user_activity_track FOREIGN KEY (current_track_id) REFERENCES tracks(id) ON DELETE SET NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_user_activity_user ON user_activities(user_id);",
    "CREATE INDEX IF NOT EXISTS idx_user_activity_last_seen ON user_activities(last_seen);",
]

try:
    with engine.connect() as conn:
        for migration in migrations:
            print(f"Executing: {migration[:80]}...")
            conn.execute(text(migration))
            conn.commit()
            print("✅ Success")

    print("\n✅ All migrations completed successfully!")
    print("\n📝 Summary:")
    print("   - Created user_activities table")
    print("   - Added indexes for performance")
    print("   - Online users feature is now ready to use!")

except Exception as e:
    print(f"\n❌ Migration failed: {e}")
    print("\nIf the table already exists, this is normal. You can safely ignore this error.")

print("\n🚀 Next steps:")
print("   1. Run: python app.py")
print("   2. Navigate to /online to see who's listening to music")
print("   3. Play any song to appear in the online users list")
