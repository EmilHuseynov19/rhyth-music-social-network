"""
Production entry point (used on Render and any other host running gunicorn):

    gunicorn wsgi:app --workers 1 --threads 4 --bind 0.0.0.0:$PORT

On start it creates any missing tables, starts the background matcher, and,
if the lyrics library is empty, loads lyrics for a few artists in the
background so lyrics search works on a brand-new deployment.

Run a single worker: the matcher runs inside the web process, and more
workers would each start their own copy.
"""
import os
import threading

from werkzeug.middleware.proxy_fix import ProxyFix

from app import app, db, lyrics_library, start_matcher_thread

# Behind Render's proxy: trust its X-Forwarded-* headers so Flask knows the
# real client address and that the site is served over https.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
if os.environ.get("RENDER") or os.environ.get("SECURE_COOKIES") == "1":
    app.config.update(SESSION_COOKIE_SECURE=True, REMEMBER_COOKIE_SECURE=True)

SEED_ARTISTS = [a.strip() for a in os.environ.get(
    "LYRICS_SEED_ARTISTS", "Кино,Ласковый май,Ирина Аллегрова,Фристайл,Queen,The Beatles").split(",") if a.strip()]


def _seed_lyrics_if_empty():
    with app.app_context():
        try:
            if lyrics_library.song_count(db.engine, max_age=0) > 0:
                return
            for artist in SEED_ARTISTS:
                added = lyrics_library.seed_from_lrclib(db.engine, artist, max_songs=25)
                print(f"[Lyrics] seeded {artist}: {added} song(s)", flush=True)
        except Exception as e:
            print(f"[Lyrics] initial seeding failed: {e}", flush=True)


with app.app_context():
    db.create_all()
    lyrics_library.ensure_schema(db.engine)

start_matcher_thread()
threading.Thread(target=_seed_lyrics_if_empty, name="lyrics-seed", daemon=True).start()
