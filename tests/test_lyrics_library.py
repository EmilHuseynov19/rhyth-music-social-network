"""
Tests for the lyrics library.

The word-correction tests need nothing. The database tests need a PostgreSQL
database they may wipe; point TEST_DATABASE_URL at one, e.g.
    TEST_DATABASE_URL=postgresql://postgres:<password>@localhost:5432/rhyth_test
Without it they are skipped. LRCLIB is never contacted: its API is mocked.

Run from the project folder:  python -m unittest discover tests
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lyrics_library as L  # noqa: E402

TEST_DB = os.environ.get("TEST_DATABASE_URL")

SONGS = [
    {"source_id": 1, "title": "Зимняя песня", "artist": "Тестовый Артист",
     "lyrics": "Снежинки на ресницах падали\nИ зачарованно играли мы\nПод белым небом до утра"},
    {"source_id": 2, "title": "Летняя", "artist": "Другой",
     "lyrics": "Солнце над морем светит ярко\nМы играли на песке весь день"},
    {"source_id": 3, "title": "Night Drive", "artist": "Band",
     "lyrics": "Just turn yourself into anything you think\nDriving through the night"},
]


class WordTests(unittest.TestCase):
    def setUp(self):
        vocab = {}
        for s in SONGS:
            for w in L.tokenize(f"{s['title']} {s['artist']} {s['lyrics']}"):
                vocab[w] = vocab.get(w, 0) + 1
        self.known = lambda w: w in vocab
        self.candidates = lambda w: [(v, n) for v, n in vocab.items()
                                     if v[0] == w[0] and abs(len(v) - len(w)) <= 2]

    def test_tokenize_lowercases_and_replaces_yo(self):
        self.assertEqual(L.tokenize("Ёлка, ЁЖ! 2024 don't"), ["елка", "еж", "don", "t"])

    def test_known_word_is_kept(self):
        self.assertEqual(L.correct_word("ресницах", self.known, self.candidates), (["ресницах"], False))

    def test_typo_is_corrected(self):
        self.assertEqual(L.correct_word("рисницах", self.known, self.candidates), (["ресницах"], True))

    def test_glued_words_are_split(self):
        self.assertEqual(L.correct_word("изачеровна", self.known, self.candidates), (["и", "зачарованно"], True))
        self.assertEqual(L.correct_word("justturn", self.known, self.candidates), (["just", "turn"], True))

    def test_sound_alike_vowels_count_as_close(self):
        self.assertGreater(L.similarity("зачеровна", "зачарованно"), L.fuzz.ratio("зачеровна", "зачарованно"))

    def test_unknown_word_is_dropped(self):
        self.assertEqual(L.correct_word("шшшшш", self.known, self.candidates), ([], True))

    def test_mark_words_highlights_matches(self):
        parts = L.mark_words("Снежинки на ресницах", {"снежинки", "ресницах"})
        self.assertEqual([p["text"] for p in parts if p["hit"]], ["Снежинки", "ресницах"])
        self.assertEqual("".join(p["text"] for p in parts), "Снежинки на ресницах")

    def test_best_snippet_picks_the_line_with_most_words(self):
        snippet, hits = L._best_snippet(SONGS[0]["lyrics"], {"зачарованно", "играли"})
        self.assertIn("зачарованно играли", snippet)
        self.assertEqual(hits, 2)


@unittest.skipUnless(TEST_DB, "set TEST_DATABASE_URL to a PostgreSQL test database")
class LibraryDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from sqlalchemy import create_engine, text
        cls.engine = create_engine(TEST_DB)
        with cls.engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS lyrics_songs, lyrics_words"))
        L.ensure_schema(cls.engine)
        L.add_songs(cls.engine, SONGS)

    def test_search_with_typos_and_glued_words(self):
        r = L.search(self.engine, "Снежинки на рисницах падали изачеровна играли мы")
        self.assertEqual(r["matches"][0]["title"], "Зимняя песня")
        self.assertEqual(r["matches"][0]["score"], 100)
        self.assertIn("ресницах", r["searched_for"])
        self.assertIn("зачарованно", r["searched_for"])
        self.assertEqual(r["corrections"], 2)

    def test_partial_match_still_found(self):
        r = L.search(self.engine, "мы играли на песке шшшш")
        self.assertEqual(r["matches"][0]["title"], "Летняя")
        self.assertEqual(r["skipped"], ["шшшш"])

    def test_adding_the_same_song_twice_is_ignored(self):
        self.assertEqual(L.add_songs(self.engine, [SONGS[0]]), 0)

    def test_song_count(self):
        self.assertGreaterEqual(L.song_count(self.engine, max_age=0), 3)
        self.assertTrue(L.is_available(self.engine))

    def test_fetch_lyrics_from_lrclib_is_stored(self):
        record = [{"id": 99, "trackName": "Группа крови", "artistName": "Кино", "albumName": "Группа крови",
                   "duration": 280, "instrumental": False, "plainLyrics": "Тёплое место, но улицы ждут"}]
        with mock.patch.object(L, "_lrclib_get", return_value=record) as get:
            self.assertTrue(L.fetch_lyrics_for(self.engine, "Группа крови", "Кино"))
        self.assertEqual(get.call_args.args[1], {"track_name": "Группа крови", "artist_name": "Кино"})
        r = L.search(self.engine, "теплое место улицы")
        self.assertEqual(r["matches"][0]["title"], "Группа крови")

    def test_import_from_lrclib_dump(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dump.sqlite3")
            src = sqlite3.connect(path)
            src.executescript("""
                CREATE TABLE tracks (id INTEGER PRIMARY KEY, name TEXT, artist_name TEXT, album_name TEXT,
                                     duration FLOAT, last_lyrics_id INTEGER);
                CREATE TABLE lyrics (id INTEGER PRIMARY KEY, plain_lyrics TEXT, track_id INTEGER,
                                     has_plain_lyrics BOOLEAN, instrumental BOOLEAN);
                INSERT INTO tracks VALUES (10, 'Русская', 'А', 'X', 200, 100), (11, 'English', 'B', 'Y', 180, 101),
                                          (12, 'Instrumental', 'C', 'Z', 90, 102);
                INSERT INTO lyrics VALUES (100, 'Вьюга кружит над полями', 10, 1, 0),
                                          (101, 'Wind over the fields', 11, 1, 0),
                                          (102, NULL, 12, 0, 1);
            """)
            src.commit()
            src.close()
            added = L.import_lrclib_dump(self.engine, path, cyrillic_only=True, progress=lambda *_: None)
        self.assertEqual(added, 1)
        self.assertEqual(L.search(self.engine, "вьюга кружит")["matches"][0]["title"], "Русская")
        self.assertEqual(L.search(self.engine, "wind over the fields")["matches"], [])


if __name__ == "__main__":
    unittest.main()
