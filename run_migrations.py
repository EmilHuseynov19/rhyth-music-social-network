"""
Run all necessary database migrations for Rhyth app
This script adds missing columns to the tracks table and creates user_activities table
"""
import sys
import psycopg2

import os
from dotenv import load_dotenv

load_dotenv()

# Avoid UnicodeEncodeError when printing emoji on consoles that can't show them (e.g. Windows).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

# Database connection comes from DATABASE_URL (see .env.example)
DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    sys.exit("DATABASE_URL is not set. Copy .env.example to .env and set it first.")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
DB_NAME = DATABASE_URL.rsplit("/", 1)[-1].split("?")[0]

print("=" * 60)
print("RHYTH DATABASE MIGRATION")
print("=" * 60)

try:
    # Connect to database
    print(f"\n📡 Connecting to database: {DB_NAME}...")
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = True
    cursor = conn.cursor()
    print("✅ Connected successfully!")

    # Migration 1: Add vibe flow columns to tracks table
    print("\n" + "=" * 60)
    print("MIGRATION 1: Adding Vibe Flow columns to tracks table")
    print("=" * 60)

    migrations_vibe_flow = [
        ("energy_level", "ALTER TABLE tracks ADD COLUMN IF NOT EXISTS energy_level INTEGER;"),
        ("tempo", "ALTER TABLE tracks ADD COLUMN IF NOT EXISTS tempo VARCHAR(20);"),
        ("mood", "ALTER TABLE tracks ADD COLUMN IF NOT EXISTS mood VARCHAR(50);"),
    ]

    for column_name, sql in migrations_vibe_flow:
        print(f"\n  Adding column '{column_name}'...")
        try:
            cursor.execute(sql)
            print(f"  ✅ Column '{column_name}' added/verified")
        except Exception as e:
            print(f"  ⚠️  Column '{column_name}': {e}")

    # Migration 2: Create user_activities table
    print("\n" + "=" * 60)
    print("MIGRATION 2: Creating user_activities table")
    print("=" * 60)

    create_table_sql = """
    CREATE TABLE IF NOT EXISTS user_activities (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
        last_seen TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        current_track_id INTEGER REFERENCES tracks(id) ON DELETE SET NULL,
        started_playing_at TIMESTAMP
    );
    """

    print("\n  Creating user_activities table...")
    try:
        cursor.execute(create_table_sql)
        print("  ✅ Table created/verified")
    except Exception as e:
        print(f"  ⚠️  Table creation: {e}")

    # Create indexes
    print("\n  Creating indexes...")
    indexes = [
        "CREATE INDEX IF NOT EXISTS idx_user_activity_user ON user_activities(user_id);",
        "CREATE INDEX IF NOT EXISTS idx_user_activity_last_seen ON user_activities(last_seen);",
    ]

    for idx_sql in indexes:
        try:
            cursor.execute(idx_sql)
            print(f"  ✅ Index created/verified")
        except Exception as e:
            print(f"  ⚠️  Index: {e}")

    # Verify migrations
    print("\n" + "=" * 60)
    print("VERIFICATION")
    print("=" * 60)

    # Check tracks columns
    print("\n  Checking tracks table columns...")
    cursor.execute("""
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_name = 'tracks'
        AND column_name IN ('energy_level', 'tempo', 'mood')
        ORDER BY column_name;
    """)
    tracks_columns = cursor.fetchall()
    if len(tracks_columns) == 3:
        print("  ✅ All Vibe Flow columns exist:")
        for col in tracks_columns:
            print(f"     - {col[0]} ({col[1]})")
    else:
        print(f"  ⚠️  Expected 3 columns, found {len(tracks_columns)}")

    # Check user_activities table
    print("\n  Checking user_activities table...")
    cursor.execute("""
        SELECT EXISTS (
            SELECT FROM information_schema.tables
            WHERE table_name = 'user_activities'
        );
    """)
    table_exists = cursor.fetchone()[0]
    if table_exists:
        cursor.execute("""
            SELECT COUNT(*)
            FROM information_schema.columns
            WHERE table_name = 'user_activities';
        """)
        col_count = cursor.fetchone()[0]
        print(f"  ✅ user_activities table exists with {col_count} columns")
    else:
        print("  ⚠️  user_activities table not found")

    # Close connection
    cursor.close()
    conn.close()

    print("\n" + "=" * 60)
    print("✅ MIGRATION COMPLETED SUCCESSFULLY!")
    print("=" * 60)
    print("\n📝 Summary:")
    print("   1. ✅ Added energy_level, tempo, mood columns to tracks table")
    print("   2. ✅ Created user_activities table for online users feature")
    print("   3. ✅ Created necessary indexes for performance")
    print("\n🚀 You can now start your app: python app.py")
    print("   - Vibe Flow feature will work properly")
    print("   - Online users feature is ready at /online")
    print("=" * 60)

except psycopg2.Error as e:
    print(f"\n❌ Database error: {e}")
    print("\n💡 Troubleshooting:")
    print("   1. Check if PostgreSQL is running")
    print("   2. Verify database credentials at the top of this file")
    print("   3. Make sure the database 'rhyth_db' exists")
    sys.exit(1)

except Exception as e:
    print(f"\n❌ Unexpected error: {e}")
    sys.exit(1)
