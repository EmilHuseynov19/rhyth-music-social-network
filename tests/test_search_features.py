"""
Tests for hum-to-search and the search page's lyrics mode. External services
are mocked, so no API keys or network are needed.

Run from the project folder:  python -m unittest discover tests
"""
import base64
import hashlib
import hmac
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Configure before importing the app: throwaway SQLite DB, no CSRF, no background matcher.
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["DISABLE_MATCHER"] = "1"

import hum_recognition  # noqa: E402
import lyrics_library  # noqa: E402
import app as rhyth  # noqa: E402


ACR_ENV = {"ACRCLOUD_HOST": "identify-eu-west-1.acrcloud.com",
           "ACRCLOUD_ACCESS_KEY": "key123", "ACRCLOUD_ACCESS_SECRET": "secret456"}


class HumParsingTests(unittest.TestCase):
    def test_humming_results_sorted_and_deduplicated(self):
        payload = {"status": {"code": 0, "msg": "Success"}, "metadata": {"humming": [
            {"title": "Low", "artists": [{"name": "A"}], "score": 0.41},
            {"title": "High", "artists": [{"name": "B"}, {"name": "C"}], "score": 0.87},
            {"title": "High", "artists": [{"name": "B"}, {"name": "C"}], "score": 0.80},
        ]}}
        self.assertEqual(hum_recognition.parse_matches(payload), [
            {"title": "High", "artist": "B, C", "score": 0.87},
            {"title": "Low", "artist": "A", "score": 0.41},
        ])

    def test_music_results_scores_scaled_to_0_1(self):
        payload = {"status": {"code": 0}, "metadata": {"music": [
            {"title": "Song", "artists": [{"name": "X"}], "score": 100}]}}
        self.assertEqual(hum_recognition.parse_matches(payload)[0]["score"], 1.0)

    def test_no_result_is_empty_list(self):
        self.assertEqual(hum_recognition.parse_matches({"status": {"code": 1001, "msg": "No result"}}), [])

    def test_service_error_raises(self):
        with self.assertRaises(hum_recognition.HumRecognitionError):
            hum_recognition.parse_matches({"status": {"code": 3001, "msg": "Missing/Invalid Access Key"}})


class HumRequestTests(unittest.TestCase):
    @mock.patch.dict(os.environ, ACR_ENV)
    @mock.patch("hum_recognition.time.time", return_value=1700000000)
    @mock.patch("hum_recognition.requests.post")
    def test_identify_sends_signed_request(self, post, _time):
        post.return_value.json.return_value = {"status": {"code": 1001}}
        self.assertEqual(hum_recognition.identify(b"RIFF....audio"), [])

        url = post.call_args.args[0]
        data = post.call_args.kwargs["data"]
        files = post.call_args.kwargs["files"]
        self.assertEqual(url, "https://identify-eu-west-1.acrcloud.com/v1/identify")
        expected_sig = base64.b64encode(hmac.new(
            b"secret456", b"POST\n/v1/identify\nkey123\naudio\n1\n1700000000", hashlib.sha1).digest()).decode()
        self.assertEqual(data["signature"], expected_sig)
        self.assertEqual(data["sample_bytes"], str(len(b"RIFF....audio")))
        self.assertEqual(files["sample"][1], b"RIFF....audio")

    def test_identify_without_keys_raises(self):
        with mock.patch.dict(os.environ, {k: "" for k in ACR_ENV}):
            with self.assertRaises(hum_recognition.HumRecognitionError):
                hum_recognition.identify(b"x" * 2000)


class EndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rhyth.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        with rhyth.app.app_context():
            rhyth.db.create_all()
            user = rhyth.User(email="t@test.local", display_name="T")
            user.set_password("pw")
            rhyth.db.session.add(user)
            rhyth.db.session.commit()

    def setUp(self):
        rhyth._hum_usage.clear()
        self.client = rhyth.app.test_client()
        self.client.post("/login", data={"email": "t@test.local", "password": "pw"})

    def _post_hum(self, size=5000):
        return self.client.post("/api/hum", data={"audio": (io.BytesIO(b"R" * size), "hum.wav")},
                                content_type="multipart/form-data")

    def test_hum_not_configured_returns_503(self):
        with mock.patch.object(hum_recognition, "is_configured", return_value=False):
            self.assertEqual(self._post_hum().status_code, 503)

    def test_hum_returns_matches(self):
        matches = [{"title": "Song", "artist": "X", "score": 0.9}]
        with mock.patch.object(hum_recognition, "is_configured", return_value=True), \
             mock.patch.object(hum_recognition, "identify", return_value=matches):
            resp = self._post_hum()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {"ok": True, "matches": matches})

    def test_hum_rejects_too_short_and_too_long(self):
        with mock.patch.object(hum_recognition, "is_configured", return_value=True):
            self.assertEqual(self._post_hum(size=10).status_code, 400)
            self.assertEqual(self._post_hum(size=rhyth.HUM_MAX_BYTES + 10).status_code, 413)

    def test_hum_daily_limit(self):
        with mock.patch.object(hum_recognition, "is_configured", return_value=True), \
             mock.patch.object(hum_recognition, "identify", return_value=[]), \
             mock.patch.object(rhyth, "HUM_DAILY_LIMIT", 2):
            codes = [self._post_hum().status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    def test_lyrics_mode_shows_matches_and_name_results(self):
        found = {"matches": [{"title": "Снежинки", "artist": "Артист", "score": 92,
                              "snippet_parts": [{"text": "снежинки", "hit": True}, {"text": " на ресницах", "hit": False}]}],
                 "searched_for": "снежинки на ресницах", "corrections": 1, "skipped": ["зноишь"],
                 "searched_words": [{"text": "снежинки", "changed": False}, {"text": "ресницах", "changed": True}]}
        with mock.patch.object(lyrics_library, "is_available", return_value=True),              mock.patch.object(lyrics_library, "search", return_value=found),              mock.patch.object(rhyth, "get_songs", return_value=[]) as get_songs:
            resp = self.client.post("/search", data={"q": "снежинки на рисницах зноишь", "mode": "lyrics"})
        html = resp.get_data(as_text=True)
        self.assertIn("Songs with these words", html)
        self.assertIn('data-query="Артист Снежинки"', html)
        self.assertIn("<mark>снежинки</mark>", html)
        self.assertIn("92% match", html)
        self.assertIn("<strong class=\"text-body\">ресницах</strong>", html)
        self.assertIn("1 word corrected", html)
        self.assertIn("skipped: зноишь", html)
        get_songs.assert_called_once_with("снежинки на рисницах зноишь")

    def test_lyrics_mode_with_empty_library_falls_back_to_name_search(self):
        with mock.patch.object(lyrics_library, "is_available", return_value=False),              mock.patch.object(rhyth, "get_songs", return_value=[]):
            html = self.client.post("/search", data={"q": "abc", "mode": "lyrics"}).get_data(as_text=True)
        self.assertIn("lyrics library is empty so far", html)

    def test_saving_a_song_fetches_its_lyrics(self):
        with mock.patch.object(lyrics_library, "fetch_lyrics_in_background") as fetch:
            resp = self.client.post("/api/add_track", json={
                "external_id": "x1", "title": "Группа крови", "artist": "Кино", "stream_url": "https://example.invalid/a.mp3"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(fetch.call_args.args[2:], ("Группа крови", "Кино"))


if __name__ == "__main__":
    unittest.main()
