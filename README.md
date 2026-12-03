# Rhyth — music social network

Rhyth connects people through the music they listen to. You search for songs, play them in a player that stays on screen across pages, and save them to your playlist. Rhyth notices when someone else saves the same track, introduces you, and lets you chat, follow each other and see what people are listening to right now.

## Features

- **Accounts:** sign up and log in with email and password
- **Music search and playback:** search tracks and play them in a persistent bottom-of-page player (play/pause, next/previous, shuffle, repeat, seek)
- **Playlist:** one personal playlist per user, no size limit
- **Taste matching:** a background job (every 5 minutes by default) finds users who saved the same track and opens a chat between them
- **Messaging:** one-to-one chat threads with unread counts
- **Who's online:** users active in the last 15 minutes and what they're playing
- **Social:** follow/unfollow, profiles, activity feed, notifications
- **Recommendations:** tracks from the users whose playlists overlap most with yours
- **Vibe Flow:** builds a chain of songs that fit together (artist, energy, tempo, mood)
- **Mobile API (not wired in yet):** JSON endpoints in `mobile_api.py`

## Tech stack

Python 3.10+ · Flask 3 · Flask-Login · Flask-WTF (CSRF) · SQLAlchemy 2 · PostgreSQL · Bootstrap 5 · vanilla JavaScript

## Quick start

1. **Install PostgreSQL** (https://www.postgresql.org/download/) and create the database:

   ```
   psql -U postgres -c "CREATE DATABASE rhyth_db;"
   ```

2. **Create your `.env`** from the template and fill it in:

   ```
   cp .env.example .env
   ```

   - `DATABASE_URL`: your PostgreSQL connection, e.g. `postgresql://postgres:<password>@localhost:5432/rhyth_db`
   - `SECRET_KEY`: generate one with `python -c "import secrets; print(secrets.token_hex(32))"`

3. **Run it.** The start scripts create a virtual environment on first run and install the requirements:

   - Windows: `.\start_app.ps1`
   - macOS / Linux: `./start_app.sh`

   Or by hand:

   ```
   python -m venv venv
   venv\Scripts\activate        # Windows
   source venv/bin/activate     # macOS / Linux
   pip install -r requirements.txt
   python app.py
   ```

4. Open http://localhost:5000

Tables are created automatically on start. To create them without starting the server: `flask --app app init-db`.

## Configuration (`.env`)

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `DATABASE_URL` | yes | — | PostgreSQL connection string |
| `SECRET_KEY` | yes, unless `FLASK_DEBUG=1` | — | Signs sessions and CSRF tokens |
| `FLASK_DEBUG` | no | `0` | `1` turns on debug mode and auto-reload. Local use only |
| `HOST` | no | `127.0.0.1` | `0.0.0.0` makes the app reachable from other devices |
| `PORT` | no | `5000` | Port to serve on |
| `MATCH_INTERVAL_SECONDS` | no | `300` | How often the matcher runs |
| `DISABLE_MATCHER` | no | `0` | `1` turns the matcher off |

## Upgrading an existing database

If your database was created by an older version, these scripts add the newer columns and tables (they read `DATABASE_URL` from `.env`):

```
python run_migrations.py
```

## Project layout

```
app.py                  Flask app: models, routes, matcher, Vibe Flow
mobile_api.py           JSON API for a future mobile app (not registered yet)
templates/              Jinja pages (all extend base.html)
run_migrations.py       Schema upgrades for older databases
migrate_*.py            Individual older migrations
start_app.ps1 / .sh     Start scripts
docs/                   Notes on individual features (player, Play Now, playlist)
```

## Known limitations

- **Music source.** Search and streaming currently scrape Mail.ru Music and link directly to its MP3 files. This is not a licensed source and breaks whenever Mail.ru changes its pages. A public release needs a licensed source (for example Spotify/Deezer/SoundCloud APIs or YouTube embeds) or user-uploaded music.
- When the database has no tracks yet, the home page shows royalty-free SoundHelix demo tracks.
- The matcher runs inside the web process. Under several server workers it would run once per worker.
- Vibe Flow uses track energy, tempo and mood, but nothing fills those in yet, so it falls back to artist matching plus randomness.
- No automated tests yet.
