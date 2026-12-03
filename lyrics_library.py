"""
Rhyth's own lyrics library: find a song from a line of its words, typos and all.

Lyrics come from LRCLIB (https://lrclib.net), a free, open lyrics database, and
are stored in Rhyth's PostgreSQL. No API keys, no paid services.

How the library fills up:
  1. Automatically: when a user saves a song, its lyrics are fetched from the LRCLIB API.
  2. On demand:     flask --app app lyrics-seed "Аллегрова" "Фристайл"
  3. In bulk:       flask --app app import-lyrics path/to/lrclib-db-dump.sqlite3 [--cyrillic-only]

How search works:
  - Query words are lower-cased, "ё" becomes "е", and each word is checked against
    the library's own vocabulary. Unknown words are corrected to the closest known
    word ("рисницах" -> "ресницах"), or split when two words were typed together
    ("изачеровна" -> "и" + "зачарованно").
  - PostgreSQL full-text search (the built-in 'simple' configuration, which works
    for any language) finds songs with those words; the best-matching line is
    returned as a snippet with the matched words marked.

PostgreSQL only. On other databases the feature reports itself unavailable.
"""
import re
import sqlite3
import threading
import time
from collections import Counter

import requests
from rapidfuzz import fuzz
from sqlalchemy import text

LRCLIB_API = "https://lrclib.net/api"
USER_AGENT = "Rhyth/0.1 (music social network)"
WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
MAX_QUERY_WORDS = 12
CORRECTION_MIN_SCORE = 75
SPLIT_MIN_SCORE = 80

SCHEMA_SQL = [
    """
    CREATE TABLE IF NOT EXISTS lyrics_songs (
        id SERIAL PRIMARY KEY,
        source TEXT NOT NULL DEFAULT 'lrclib',
        source_id BIGINT,
        title TEXT NOT NULL,
        artist TEXT NOT NULL DEFAULT '',
        album TEXT,
        duration REAL,
        lyrics TEXT NOT NULL,
        search TSVECTOR GENERATED ALWAYS AS (
            to_tsvector('simple', translate(lower(title || ' ' || artist || ' ' || lyrics), 'ё', 'е'))
        ) STORED,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS lyrics_songs_title_artist ON lyrics_songs (lower(title), lower(artist))",
    "CREATE INDEX IF NOT EXISTS lyrics_songs_search ON lyrics_songs USING GIN (search)",
    """
    CREATE TABLE IF NOT EXISTS lyrics_words (
        word TEXT PRIMARY KEY,
        first TEXT NOT NULL,
        len SMALLINT NOT NULL,
        freq INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS lyrics_words_first_len ON lyrics_words (first, len)",
]

# Short words that are often typed glued to the next word ("изачарованно", "вдоль" is fine).
GLUE_PREFIXES = set("иваксуоя") | {"не", "на", "по", "за", "до", "из", "от", "a", "i"}


# ---------------------------------------------------------------- text helpers

def normalize(s: str) -> str:
    return (s or "").lower().replace("ё", "е")


def tokenize(s: str) -> list:
    """Words as PostgreSQL's 'simple' parser sees them: runs of letters, lower-cased, ё -> е."""
    return WORD_RE.findall(normalize(s))


# ---------------------------------------------------------------- schema / status

def is_postgres(engine) -> bool:
    return engine.dialect.name == "postgresql"


def ensure_schema(engine) -> bool:
    """Create the library tables if missing. Returns False (and does nothing) on non-PostgreSQL."""
    if not is_postgres(engine):
        return False
    with engine.begin() as conn:
        for sql in SCHEMA_SQL:
            conn.execute(text(sql))
    return True


_count_cache = {"at": 0.0, "count": 0}


def song_count(engine, max_age: float = 60.0) -> int:
    """Number of songs in the library (cached briefly; 0 when unavailable)."""
    if not is_postgres(engine):
        return 0
    now = time.time()
    if now - _count_cache["at"] < max_age:
        return _count_cache["count"]
    try:
        with engine.connect() as conn:
            exists = conn.execute(text("SELECT to_regclass('lyrics_songs')")).scalar()
            count = conn.execute(text("SELECT count(*) FROM lyrics_songs")).scalar() if exists else 0
    except Exception as e:  # database down etc.: treat as unavailable
        print(f"[Lyrics] library status check failed: {e}")
        count = 0
    _count_cache.update(at=now, count=int(count or 0))
    return _count_cache["count"]


def is_available(engine) -> bool:
    return song_count(engine) > 0


# ---------------------------------------------------------------- storing songs

def _flush_words(conn, counter: Counter):
    if not counter:
        return
    rows = [{"w": w, "f": w[0], "l": min(len(w), 32767), "n": n} for w, n in counter.items()]
    conn.execute(text("""
        INSERT INTO lyrics_words (word, first, len, freq) VALUES (:w, :f, :l, :n)
        ON CONFLICT (word) DO UPDATE SET freq = lyrics_words.freq + EXCLUDED.freq
    """), rows)
    counter.clear()


def add_songs(engine, songs, word_counter: Counter = None) -> int:
    """Insert songs ({title, artist, album, duration, lyrics, source_id}); skips ones already stored.

    Returns how many were new. Vocabulary counts are added for new songs only.
    """
    own_counter = word_counter is None
    counter = Counter() if own_counter else word_counter
    added = 0
    with engine.begin() as conn:
        for s in songs:
            title = (s.get("title") or "").strip()
            lyrics = (s.get("lyrics") or "").strip()
            if not title or not lyrics:
                continue
            row = conn.execute(text("""
                INSERT INTO lyrics_songs (source, source_id, title, artist, album, duration, lyrics)
                VALUES (:source, :source_id, :title, :artist, :album, :duration, :lyrics)
                ON CONFLICT DO NOTHING RETURNING id
            """), {
                "source": s.get("source", "lrclib"), "source_id": s.get("source_id"),
                "title": title, "artist": (s.get("artist") or "").strip(), "album": s.get("album"),
                "duration": s.get("duration"), "lyrics": lyrics,
            }).first()
            if row:
                added += 1
                counter.update(set(tokenize(f"{title} {s.get('artist') or ''} {lyrics}")))
        if own_counter:
            _flush_words(conn, counter)
    if added:
        _count_cache["at"] = 0.0
    return added


# ---------------------------------------------------------------- LRCLIB API

def _lrclib_get(path: str, params: dict, timeout: int = 15):
    resp = requests.get(f"{LRCLIB_API}{path}", params=params, timeout=timeout,
                        headers={"User-Agent": USER_AGENT})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def _from_lrclib_record(r: dict) -> dict:
    return {"source_id": r.get("id"), "title": r.get("trackName") or r.get("name"),
            "artist": r.get("artistName") or "", "album": r.get("albumName"),
            "duration": r.get("duration"), "lyrics": r.get("plainLyrics")}


def fetch_lyrics_for(engine, title: str, artist: str = "") -> bool:
    """Look up one song on LRCLIB and store its lyrics. Returns True if a new song was stored."""
    if not is_postgres(engine) or not title:
        return False
    try:
        params = {"track_name": title}
        if artist:
            params["artist_name"] = artist
        results = _lrclib_get("/search", params) or []
    except requests.RequestException as e:
        print(f"[Lyrics] LRCLIB lookup failed for {artist} - {title}: {e}")
        return False
    for r in results:
        if r.get("plainLyrics") and not r.get("instrumental"):
            return add_songs(engine, [_from_lrclib_record(r)]) > 0
    return False


def fetch_lyrics_in_background(app, engine, title: str, artist: str = ""):
    """Fire-and-forget version used when a user saves a song, so the request isn't slowed down."""
    if not is_postgres(engine):
        return

    def run():
        with app.app_context():
            try:
                ensure_schema(engine)
                fetch_lyrics_for(engine, title, artist)
            except Exception as e:
                print(f"[Lyrics] background fetch failed: {e}")

    threading.Thread(target=run, name="lyrics-fetch", daemon=True).start()


def seed_from_lrclib(engine, query: str, max_songs: int = 20) -> int:
    """Store lyrics for LRCLIB search results (by title/artist/album keywords)."""
    results = _lrclib_get("/search", {"q": query}) or []
    songs = [_from_lrclib_record(r) for r in results if r.get("plainLyrics") and not r.get("instrumental")]
    return add_songs(engine, songs[:max_songs])


# ---------------------------------------------------------------- bulk import from the LRCLIB dump

CYRILLIC_GLOB = "*[а-яА-ЯёЁ]*"


def import_lrclib_dump(engine, sqlite_path: str, cyrillic_only: bool = False, limit: int = None,
                       batch_size: int = 2000, progress=print) -> int:
    """Import plain lyrics from an LRCLIB database dump (the unpacked .sqlite3 file)."""
    ensure_schema(engine)
    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    where = ["l.has_plain_lyrics = 1", "COALESCE(l.instrumental, 0) = 0", "l.plain_lyrics IS NOT NULL"]
    if cyrillic_only:
        where.append(f"l.plain_lyrics GLOB '{CYRILLIC_GLOB}'")
    sql = f"""
        SELECT t.id, t.name, t.artist_name, t.album_name, t.duration, l.plain_lyrics
        FROM tracks t JOIN lyrics l ON l.id = t.last_lyrics_id
        WHERE {' AND '.join(where)}
        ORDER BY t.id
    """
    if limit:
        sql += f" LIMIT {int(limit)}"

    counter, total, seen, batch = Counter(), 0, 0, []
    for tid, name, artist, album, duration, lyrics in src.execute(sql):
        seen += 1
        batch.append({"source_id": tid, "title": name, "artist": artist, "album": album,
                      "duration": duration, "lyrics": lyrics})
        if len(batch) >= batch_size:
            total += add_songs(engine, batch, counter)
            batch = []
            if len(counter) > 500_000:  # keep memory bounded on big imports
                with engine.begin() as conn:
                    _flush_words(conn, counter)
            progress(f"  read {seen:,} songs, stored {total:,}")
    if batch:
        total += add_songs(engine, batch, counter)
    with engine.begin() as conn:
        _flush_words(conn, counter)
    src.close()
    return total


# ---------------------------------------------------------------- query correction

# Unstressed Russian vowels sound alike, so people mix them up when typing from memory
# ("рисницах" for "ресницах", "зачеровна" for "зачарованно"). Comparing "sound-alike"
# forms as well as the spelling catches those mistakes.
_SOFT = str.maketrans({"и": "е", "ы": "е", "э": "е", "о": "а", "я": "а", "ю": "у"})


def _soft(w: str) -> str:
    w = w.translate(_SOFT)
    return re.sub(r"(.)\1+", r"\1", w)  # collapse doubled letters: "нн" -> "н"


def similarity(a: str, b: str) -> float:
    """0-100: how alike two words are, by spelling or by sound."""
    return max(fuzz.ratio(a, b), fuzz.ratio(_soft(a), _soft(b)))


def correct_word(word: str, known, candidates_for) -> tuple:
    """Return (replacement_words, changed) for one query word.

    known(word) -> bool: is the word in the library vocabulary?
    candidates_for(word) -> [(candidate, freq)]: likely spellings (same first letter, similar length).
    """
    if known(word):
        return [word], False

    best, best_score = None, 0.0
    for cand, freq in candidates_for(word):
        score = similarity(word, cand)
        # prefer common words a little when scores are close
        score += min(freq, 1000) / 1000.0
        if score > best_score:
            best, best_score = cand, score

    # Two words typed together: "изачеровна" -> "и" + "зачарованно"
    split, split_score = None, 0.0
    for i in range(1, len(word) - 1):
        left, right = word[:i], word[i:]
        if len(right) < 2 or not (left in GLUE_PREFIXES or (len(left) >= 3 and known(left))):
            continue
        if not known(left):
            continue
        if known(right):
            right_word, right_score = right, 100.0
        else:
            right_word, right_score = None, 0.0
            for cand, _ in candidates_for(right):
                s = similarity(right, cand)
                if s > right_score:
                    right_word, right_score = cand, s
        if right_word and right_score >= SPLIT_MIN_SCORE and right_score > split_score:
            split, split_score = [left, right_word], right_score

    if split and split_score >= max(best_score, SPLIT_MIN_SCORE):
        return split, True
    if best and best_score >= CORRECTION_MIN_SCORE:
        return [best], True
    return [], True  # unknown and uncorrectable: leave it out of the search


def _db_vocab(conn):
    cache = {}

    def known(w):
        if w not in cache:
            cache[w] = conn.execute(text("SELECT 1 FROM lyrics_words WHERE word = :w"), {"w": w}).first() is not None
        return cache[w]

    def candidates_for(w):
        rows = conn.execute(text("""
            SELECT word, freq FROM lyrics_words
            WHERE first = :f AND len BETWEEN :lo AND :hi
            ORDER BY freq DESC LIMIT 20000
        """), {"f": w[0], "lo": max(1, len(w) - 2), "hi": len(w) + 2}).all()
        return [(r[0], r[1]) for r in rows]

    return known, candidates_for


# ---------------------------------------------------------------- search

def word_weight(w: str) -> float:
    return 1.0 if len(w) >= 3 else 0.3


def _best_snippet(lyrics: str, words: set) -> tuple:
    """Find the line (or pair of lines) containing the most query words."""
    lines = [ln.strip() for ln in (lyrics or "").splitlines() if ln.strip()]
    best, best_hits = "", -1
    for i in range(len(lines)):
        for span in (1, 2):
            chunk = " / ".join(lines[i:i + span])
            hits = len(words & set(tokenize(chunk)))
            if hits > best_hits or (hits == best_hits and len(chunk) < len(best)):
                best, best_hits = chunk, hits
    return best[:220], max(best_hits, 0)


def mark_words(snippet: str, words: set) -> list:
    """Split a snippet into [{'text', 'hit'}] parts so the page can highlight matched words."""
    parts, pos = [], 0
    for m in WORD_RE.finditer(snippet):
        if m.start() > pos:
            parts.append({"text": snippet[pos:m.start()], "hit": False})
        parts.append({"text": m.group(0), "hit": normalize(m.group(0)) in words})
        pos = m.end()
    if pos < len(snippet):
        parts.append({"text": snippet[pos:], "hit": False})
    return parts


def search(engine, query: str, limit: int = 5) -> dict:
    """Find songs whose lyrics contain the query words (after typo correction).

    Returns {"matches": [{title, artist, snippet_parts, score}], "searched_for": str,
             "corrections": int, "searched_words": [{text, changed}], "skipped": [words not found]}
    """
    words = tokenize(query)[:MAX_QUERY_WORDS]
    empty = {"matches": [], "searched_for": " ".join(words), "corrections": 0,
             "searched_words": [{"text": w, "changed": False} for w in words], "skipped": []}
    if not words or not is_postgres(engine):
        return empty

    with engine.connect() as conn:
        known, candidates_for = _db_vocab(conn)
        fixed, corrections, skipped, searched_words = [], 0, [], []
        for w in words:
            replacement, changed = correct_word(w, known, candidates_for)
            fixed.extend(replacement)
            if not replacement:
                skipped.append(w)
            elif changed:
                corrections += 1
            searched_words.extend({"text": r, "changed": changed} for r in replacement)
        fixed = [w for w in fixed if w]
        # Too few recognised words: a match on one or two common words would just be noise.
        if not fixed or len(skipped) * 2 > len(words):
            return {**empty, "corrections": corrections, "skipped": skipped,
                    "searched_words": searched_words}

        # Every word must match first; if nothing does, accept songs that match most of them.
        and_q = " & ".join(fixed)
        or_q = " | ".join(dict.fromkeys(fixed))
        rows = conn.execute(text("""
            SELECT title, artist, lyrics, ts_rank_cd(search, to_tsquery('simple', :q)) AS rank
            FROM lyrics_songs WHERE search @@ to_tsquery('simple', :q)
            ORDER BY rank DESC LIMIT :n
        """), {"q": and_q, "n": limit * 4}).all()
        if not rows:
            rows = conn.execute(text("""
                SELECT title, artist, lyrics, ts_rank_cd(search, to_tsquery('simple', :q)) AS rank
                FROM lyrics_songs WHERE search @@ to_tsquery('simple', :q)
                ORDER BY rank DESC LIMIT :n
            """), {"q": or_q, "n": limit * 10}).all()

    wanted = set(fixed)
    total_weight = sum(word_weight(w) for w in wanted)
    matches = []
    for title, artist, lyrics, rank in rows:
        song_words = set(tokenize(f"{title} {artist} {lyrics}"))
        found = wanted & song_words
        # Tiny words ("и", "ты") are in almost every song, so they count for little.
        coverage = sum(word_weight(w) for w in found) / total_weight
        if coverage < 0.5 or not any(len(w) >= 4 for w in found):
            continue
        snippet, line_hits = _best_snippet(lyrics, wanted)
        # Score: how many of the words the song has, plus a bonus when they sit together in one line.
        score = round(100 * (0.7 * coverage + 0.3 * (line_hits / len(wanted))))
        matches.append({"title": title, "artist": artist, "score": min(score, 100),
                        "snippet_parts": mark_words(snippet, wanted), "_rank": rank})
    matches.sort(key=lambda m: (m["score"], m["_rank"]), reverse=True)
    for m in matches:
        m.pop("_rank", None)
    return {"matches": matches[:limit], "searched_for": " ".join(fixed), "corrections": corrections,
            "searched_words": searched_words, "skipped": skipped}
