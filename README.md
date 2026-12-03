# Rhyth — music social network

Rhyth connects people through the music they listen to. You search for songs, play them in a player that stays on screen across pages, and save them to your playlist. Rhyth notices when someone else saves the same track, introduces you, and lets you chat, follow each other and see what people are listening to right now.

## Features

- **Accounts:** sign up and log in with email and password
- **Music search and playback:** search tracks and play them in a persistent bottom-of-page player (play/pause, next/previous, shuffle, repeat, seek)
- **Hum to search:** hold the mic button and hum, sing or whistle a tune; Rhyth shows its best guesses, and tapping one searches for it (needs ACRCloud keys)
- **Search by lyrics:** type a line you remember, even with typos or words typed together, and Rhyth finds songs with those words. Free: Rhyth keeps its own lyrics library from LRCLIB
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

## Put it online (Render, free)

The repository includes `render.yaml`, which creates the website and its PostgreSQL database in one go.

1. Sign up at https://render.com with your GitHub account (free).
2. In the Render dashboard click **New → Blueprint**, choose **rhyth-music-social-network**, and click **Apply**.
3. Wait for the first deploy (about 5 minutes). Your link is shown at the top of the **rhyth** service, like `https://rhyth-xxxx.onrender.com`.

On its first start the site creates its tables and loads lyrics for a few artists in the background. Free-tier notes: the site sleeps after 15 minutes without visitors (the next visit takes about a minute to wake it), and Render's free database expires after 30 days unless upgraded. Search and playback use Mail.ru, which may be slower or blocked from Render's servers.

## Run it on your laptop (easiest)

You only need **Python 3.9+** and **Git**. Everything else, including the database, is set up for you.

1. Install Python and Git if you don't have them:
   - **macOS:** open Terminal and run `xcode-select --install` (installs Git and Python 3), or get Python from https://www.python.org/downloads/
   - **Windows:** install Python from https://www.python.org/downloads/ (tick **"Add python.exe to PATH"**) and Git from https://git-scm.com/download/win
2. Get the code:
   ```
   git clone https://github.com/EmilHuseynov19/rhyth-music-social-network.git
   cd rhyth-music-social-network
   git switch feature/hum-to-search
   ```
3. Start Rhyth:
   - **macOS / Linux:** `python3 run_local.py`
   - **Windows:** `python run_local.py`

The first run takes a few minutes. It installs Rhyth's packages into `.venv`, starts a built-in PostgreSQL database in `.localdb` (nothing to install separately), creates `.env` with a random secret key, loads lyrics for a few artists, and opens **http://127.0.0.1:5050** in your browser. Later runs start in seconds. Press **Ctrl+C** to stop. Your accounts and playlists stay in `.localdb`; delete that folder to start fresh.

## Quick start (with your own PostgreSQL)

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
| `ACRCLOUD_HOST`, `ACRCLOUD_ACCESS_KEY`, `ACRCLOUD_ACCESS_SECRET` | for hum search | — | From an ACRCloud project with humming recognition |
| `HUM_DAILY_LIMIT` | no | `30` | Hum searches per user per day |

## Lyrics search (free, no keys)

On the Search page choose **Words from the song** and type a line you remember. Rhyth:

1. corrects typos against the words its library knows, including Russian sound-alike mistakes ("рисницах" → "ресницах") and words typed together ("изачеровна" → "и зачарованно"),
2. finds songs containing those words with PostgreSQL full-text search,
3. shows the best-matching line with the words highlighted, plus a normal title search. Tapping a song searches for it so it can be played.

Lyrics come from [LRCLIB](https://lrclib.net), a free, open lyrics database, and are stored in Rhyth's own PostgreSQL (tables `lyrics_songs` and `lyrics_words`, created automatically). The library fills up three ways:

- **Automatically:** when someone saves a song to their playlist, its lyrics are fetched from LRCLIB in the background.
- **On demand:** load songs for artists or titles you care about:
  ```
  flask --app app lyrics-seed "Аллегрова" "Кино" "Ласковый май"
  ```
- **In bulk:** import the full LRCLIB database dump. It is very large (the November 2026 dump is about 64 GB compressed), so do this on a server with plenty of disk. Unpack it, then:
  ```
  flask --app app import-lyrics lrclib-db-dump.sqlite3 --cyrillic-only
  ```
  `--cyrillic-only` keeps only songs with Cyrillic lyrics, which keeps the library much smaller. `--limit 10000` does a trial run.

`flask --app app lyrics-stats` shows how many songs the library has. Lyrics search needs PostgreSQL; on other databases the page falls back to title search.

## Hum to search

Optional. Without keys the app works as before, and the page says the feature isn't set up.

**Hum to search (ACRCloud)**
1. Sign up at https://console.acrcloud.com (14-day free trial, then paid per recognition).
2. Create an *Audio & Video Recognition* project and attach the **humming** bucket (add the music bucket too if you also want to recognise recorded songs).
3. Copy the project's host, access key and access secret into `.env`.
4. On the Search page, hold **Hold to hum** for about 10 seconds. Rhyth records in the browser, sends a short WAV to ACRCloud, and lists its guesses. Recordings are not stored.

The microphone only works on `http://localhost` or over `https`. Opening the app from another device by IP address over plain `http` blocks the microphone.

## Tests

```
python -m unittest discover tests
```

External services are mocked, so the tests need no keys or network. The lyrics library's database tests run only when `TEST_DATABASE_URL` points to a PostgreSQL database they may wipe, for example `postgresql://postgres:<password>@localhost:5432/rhyth_test`.

## Upgrading an existing database

If your database was created by an older version, these scripts add the newer columns and tables (they read `DATABASE_URL` from `.env`):

```
python run_migrations.py
```

## Project layout

```
app.py                  Flask app: models, routes, matcher, Vibe Flow
hum_recognition.py      Hum to search (ACRCloud)
lyrics_library.py       Lyrics library and search (LRCLIB + PostgreSQL)
tests/                  Automated tests
mobile_api.py           JSON API for a future mobile app (not registered yet)
templates/              Jinja pages (all extend base.html)
run_migrations.py       Schema upgrades for older databases
migrate_*.py            Individual older migrations
run_local.py            One-command local run with a built-in database
wsgi.py, render.yaml    Production start (gunicorn) and Render deploy blueprint
start_app.ps1 / .sh     Start scripts
docs/                   Notes on individual features (player, Play Now, playlist)
```

## Known limitations

- **Music source.** Search and streaming currently scrape Mail.ru Music and link directly to its MP3 files. This is not a licensed source and breaks whenever Mail.ru changes its pages. A public release needs a licensed source (for example Spotify/Deezer/SoundCloud APIs or YouTube embeds) or user-uploaded music.
- When the database has no tracks yet, the home page shows royalty-free SoundHelix demo tracks.
- The matcher runs inside the web process. Under several server workers it would run once per worker.
- Vibe Flow uses track energy, tempo and mood, but nothing fills those in yet, so it falls back to artist matching plus randomness.
- No automated tests yet.
