"""
Hum-to-search: identify a song from a short recording of someone humming,
singing or whistling it, using ACRCloud's Identification API.

Setup (see README): create an ACRCloud project of type "Humming" (or a
project that has the humming bucket attached) and put its host, access key
and secret in .env as ACRCLOUD_HOST / ACRCLOUD_ACCESS_KEY / ACRCLOUD_ACCESS_SECRET.

Recordings are only held in memory for the request and never stored.
"""
import base64
import hashlib
import hmac
import os
import time

import requests

IDENTIFY_URI = "/v1/identify"

# ACRCloud status codes we treat specially
NO_RESULT = 1001


class HumRecognitionError(Exception):
    """Raised when the recognition service can't be used (config, network, quota)."""


def is_configured() -> bool:
    return all(os.environ.get(k) for k in ("ACRCLOUD_HOST", "ACRCLOUD_ACCESS_KEY", "ACRCLOUD_ACCESS_SECRET"))


def _sign(access_key: str, access_secret: str, timestamp: str) -> str:
    string_to_sign = "\n".join(["POST", IDENTIFY_URI, access_key, "audio", "1", timestamp])
    digest = hmac.new(access_secret.encode("ascii"), string_to_sign.encode("ascii"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def parse_matches(payload: dict, limit: int = 5) -> list:
    """Turn an ACRCloud response into [{title, artist, score}], best first.

    Humming results come back under metadata.humming; if the user held the phone
    up to real music instead, results come back under metadata.music.
    """
    status = (payload or {}).get("status") or {}
    code = status.get("code")
    if code == NO_RESULT:
        return []
    if code != 0:
        raise HumRecognitionError(f"Recognition service error {code}: {status.get('msg', 'unknown')}")

    metadata = payload.get("metadata") or {}
    raw = (metadata.get("humming") or []) + (metadata.get("music") or [])

    matches, seen = [], set()
    for item in raw:
        title = (item.get("title") or "").strip()
        artist = ", ".join(a.get("name", "").strip() for a in item.get("artists") or [] if a.get("name"))
        if not title:
            continue
        key = (title.lower(), artist.lower())
        if key in seen:
            continue
        seen.add(key)
        score = item.get("score")
        try:
            score = float(score)
            score = round(score / 100 if score > 1 else score, 2)  # humming: 0-1, music: 0-100
        except (TypeError, ValueError):
            score = None
        matches.append({"title": title, "artist": artist, "score": score})

    matches.sort(key=lambda m: m["score"] or 0, reverse=True)
    return matches[:limit]


def identify(audio_bytes: bytes, filename: str = "hum.wav", timeout: int = 15) -> list:
    """Send a recording to ACRCloud and return the best matches (may be empty)."""
    if not is_configured():
        raise HumRecognitionError("Hum search is not set up: add your ACRCloud keys to .env.")

    host = os.environ["ACRCLOUD_HOST"].replace("https://", "").replace("http://", "").strip("/")
    access_key = os.environ["ACRCLOUD_ACCESS_KEY"]
    access_secret = os.environ["ACRCLOUD_ACCESS_SECRET"]
    timestamp = str(int(time.time()))

    data = {
        "access_key": access_key,
        "sample_bytes": str(len(audio_bytes)),
        "timestamp": timestamp,
        "signature": _sign(access_key, access_secret, timestamp),
        "data_type": "audio",
        "signature_version": "1",
    }
    try:
        resp = requests.post(
            f"https://{host}{IDENTIFY_URI}",
            data=data,
            files={"sample": (filename, audio_bytes, "audio/wav")},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException as e:
        raise HumRecognitionError(f"Could not reach the recognition service: {e}") from e
    except ValueError as e:
        raise HumRecognitionError("The recognition service sent an unreadable answer.") from e

    return parse_matches(payload)
