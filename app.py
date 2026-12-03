import os
import json
import time
import threading
import random
import secrets
import sys

import click
from datetime import datetime
from itertools import combinations
from flask import Response
from dotenv import load_dotenv

import requests
from bs4 import BeautifulSoup
from flask import (
    Flask, request, redirect, url_for, flash, jsonify, abort,
    render_template
)
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from flask_login import (
    LoginManager, login_user, login_required, current_user, logout_user, UserMixin
)
from sqlalchemy import UniqueConstraint, or_, func, Index
from werkzeug.security import generate_password_hash, check_password_hash

import hum_recognition
import lyrics_library

# =========================
# App & PostgreSQL setup
# =========================
load_dotenv()

# Log lines contain emoji. On consoles that can't show them (e.g. Windows cp1252) print() would
# raise UnicodeEncodeError and turn a successful request into a 500, so replace them instead.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

app = Flask(__name__)

DEBUG = os.environ.get("FLASK_DEBUG", "0").lower() in ("1", "true", "yes")

# Secret key: required outside debug mode; a throwaway one is generated for local debugging.
SECRET_KEY = os.environ.get("SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError(
            "SECRET_KEY is not set. Copy .env.example to .env and set SECRET_KEY "
            "(generate one with: python -c \"import secrets; print(secrets.token_hex(32))\")."
        )
    SECRET_KEY = secrets.token_hex(32)
    print("[config] SECRET_KEY not set; using a temporary key (sessions reset on restart).")
app.config["SECRET_KEY"] = SECRET_KEY

# Database configuration
DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is not set. Copy .env.example to .env and set it, e.g. "
        "postgresql://postgres:<password>@localhost:5432/rhyth_db"
    )
if DATABASE_URL.startswith("postgres://"):
    # Fix for Heroku postgres:// vs postgresql:// issue
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = DATABASE_URL
if DATABASE_URL.startswith("postgresql"):
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "pool_pre_ping": True,
        "pool_size": 10,
        "max_overflow": 20,
        "pool_recycle": 300,
        "pool_timeout": 30,
    }
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

csrf = CSRFProtect(app)
db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"

# =========================
# Scraper
# =========================
BASE_URL = "https://my.mail.ru/music/search/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/100 Safari/537.36"
    )
}

def get_songs(query: str):
    """Search for songs from Mail.ru music"""
    if not query:
        return []
    
    url = f"{BASE_URL}{requests.utils.requote_uri(query)}"
    
    try:
        # Mail.ru sometimes answers a search with a temporary server error (5xx)
        # and succeeds a moment later, so try up to 3 times before giving up.
        for attempt in range(3):
            resp = requests.get(url, headers=HEADERS, timeout=20)
            if resp.status_code < 500:
                break
            print(f"[Search] Mail.ru error {resp.status_code}, retrying ({attempt + 1}/3)")
            time.sleep(0.7 * (attempt + 1))
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        out = []
        for script in soup.find_all("script", class_="data-song"):
            try:
                data = json.loads(script.string.strip())
                file_id = data.get("file")
                title = (data.get("name") or "").strip()
                author = (data.get("author") or "").strip()
                if file_id and title:
                    out.append({
                        "external_id": file_id,
                        "title": title,
                        "artist": author,
                        "stream_url": f"https://moosic.my.mail.ru/file/{file_id}.mp3",
                        "source_url": None
                    })
            except Exception:
                continue
        return out
    
    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 404:
            # No results found - not an error, just return empty
            return []
        print(f"[Search] HTTP error: {e}")
        return []
    except requests.exceptions.RequestException as e:
        print(f"[Search] Request error: {e}")
        return []
    except Exception as e:
        print(f"[Search] Unexpected error: {e}")
        return []

# =========================
# Models (PostgreSQL Optimized)
# =========================
class User(db.Model, UserMixin):
    __tablename__ = 'users'
    
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    display_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    
    playlists = db.relationship("Playlist", backref="user", lazy='dynamic', cascade="all, delete-orphan")

    def set_password(self, password: str):
        self.password_hash = generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

class Track(db.Model):
    __tablename__ = 'tracks'

    id = db.Column(db.Integer, primary_key=True)
    external_id = db.Column(db.String(128), unique=True, nullable=False, index=True)
    title = db.Column(db.String(255), nullable=False, index=True)
    artist = db.Column(db.String(255), index=True)
    source_url = db.Column(db.String(1024))
    stream_url = db.Column(db.String(1024))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    # Vibe Flow attributes
    energy_level = db.Column(db.Integer)  # 1-10 scale
    tempo = db.Column(db.String(20))  # 'slow', 'medium', 'fast'
    mood = db.Column(db.String(50))  # 'happy', 'sad', 'energetic', 'calm', etc.

class Playlist(db.Model):
    __tablename__ = 'playlists'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, default="My Music")
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    
    items = db.relationship("PlaylistItem", backref="playlist", cascade="all, delete-orphan", lazy='dynamic')
    
    __table_args__ = (
        UniqueConstraint("name", "user_id", name="uq_playlist_per_user_name"),
        Index('idx_user_name', 'user_id', 'name'),
    )

class PlaylistItem(db.Model):
    __tablename__ = 'playlist_items'
    
    id = db.Column(db.Integer, primary_key=True)
    playlist_id = db.Column(db.Integer, db.ForeignKey("playlists.id", ondelete="CASCADE"), nullable=False, index=True)
    track_id = db.Column(db.Integer, db.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False, index=True)
    added_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    
    track = db.relationship("Track")
    
    __table_args__ = (
        UniqueConstraint("playlist_id", "track_id", name="uq_track_once_in_playlist"),
        Index('idx_playlist_track', 'playlist_id', 'track_id'),
        Index('idx_track_playlist', 'track_id', 'playlist_id'),
    )

class Thread(db.Model):
    __tablename__ = 'threads'
    
    id = db.Column(db.Integer, primary_key=True)
    user_a_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    user_b_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    started_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    
    __table_args__ = (
        UniqueConstraint("user_a_id", "user_b_id", name="uq_user_pair"),
        Index('idx_thread_users', 'user_a_id', 'user_b_id'),
    )

class Message(db.Model):
    __tablename__ = 'messages'
    
    id = db.Column(db.Integer, primary_key=True)
    thread_id = db.Column(db.Integer, db.ForeignKey("threads.id", ondelete="CASCADE"), nullable=False, index=True)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    is_read = db.Column(db.Boolean, default=False, nullable=False, index=True)
    
    __table_args__ = (
        Index('idx_thread_created', 'thread_id', 'created_at'),
        Index('idx_thread_read', 'thread_id', 'is_read'),
    )

class Match(db.Model):
    __tablename__ = 'matches'

    id = db.Column(db.Integer, primary_key=True)
    user_a_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    user_b_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    track_id = db.Column(db.Integer, db.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint("user_a_id", "user_b_id", "track_id", name="uq_match_once"),
        Index('idx_match_users_track', 'user_a_id', 'user_b_id', 'track_id'),
    )

class UserActivity(db.Model):
    __tablename__ = 'user_activities'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    last_seen = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    current_track_id = db.Column(db.Integer, db.ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True)
    started_playing_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship("User", backref="activity")
    current_track = db.relationship("Track")

class Follow(db.Model):
    """Follow system - users can follow other users"""
    __tablename__ = 'follows'

    id = db.Column(db.Integer, primary_key=True)
    follower_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    followed_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    follower = db.relationship("User", foreign_keys=[follower_id], backref="following")
    followed = db.relationship("User", foreign_keys=[followed_id], backref="followers")

    __table_args__ = (
        UniqueConstraint("follower_id", "followed_id", name="uq_follow_once"),
        Index('idx_follow_pair', 'follower_id', 'followed_id'),
    )

class Notification(db.Model):
    """Notifications system for user activities"""
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    type = db.Column(db.String(50), nullable=False)  # 'follow', 'like', 'match', 'playlist_add'
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=True)  # Who triggered it
    track_id = db.Column(db.Integer, db.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=True)
    playlist_id = db.Column(db.Integer, db.ForeignKey("playlists.id", ondelete="CASCADE"), nullable=True)
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    user = db.relationship("User", foreign_keys=[user_id], backref="notifications")
    actor = db.relationship("User", foreign_keys=[actor_id])
    track = db.relationship("Track")
    playlist = db.relationship("Playlist")

class ActivityFeed(db.Model):
    """Activity feed - tracks user actions for social feed"""
    __tablename__ = 'activity_feed'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    action_type = db.Column(db.String(50), nullable=False)  # 'listen', 'add_playlist', 'follow', 'create_playlist'
    track_id = db.Column(db.Integer, db.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=True)
    playlist_id = db.Column(db.Integer, db.ForeignKey("playlists.id", ondelete="CASCADE"), nullable=True)
    target_user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    user = db.relationship("User", foreign_keys=[user_id], backref="activities")
    track = db.relationship("Track")
    playlist = db.relationship("Playlist")
    target_user = db.relationship("User", foreign_keys=[target_user_id])

class UserStats(db.Model):
    """User listening statistics and music taste profile"""
    __tablename__ = 'user_stats'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    total_listening_time = db.Column(db.Integer, default=0)  # in minutes
    total_tracks_played = db.Column(db.Integer, default=0)
    total_playlists_created = db.Column(db.Integer, default=0)
    favorite_genre = db.Column(db.String(100), nullable=True)
    favorite_artist = db.Column(db.String(255), nullable=True)
    top_energy_level = db.Column(db.Integer, default=5)  # 1-10
    top_mood = db.Column(db.String(50), nullable=True)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    user = db.relationship("User", backref="stats")

# =========================
# Auth plumbing
# =========================
@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

# =========================
# Helpers
# =========================
def get_or_create_default_playlist(user_id: int) -> Playlist:
    pl = Playlist.query.filter_by(user_id=user_id, name="My Music").first()
    if not pl:
        pl = Playlist(user_id=user_id, name="My Music")
        db.session.add(pl)
        db.session.commit()
    return pl

def _ordered_pair(a: int, b: int):
    return (a, b) if a < b else (b, a)

def get_or_create_thread(u1: int, u2: int) -> Thread:
    a, b = _ordered_pair(u1, u2)
    t = Thread.query.filter_by(user_a_id=a, user_b_id=b).first()
    if not t:
        t = Thread(user_a_id=a, user_b_id=b)
        db.session.add(t)
        db.session.commit()
    return t

def _system_notify_pair_about_track(u1: int, u2: int, track: Track):
    thread = get_or_create_thread(u1, u2)
    body = f"Both of you have added **{(track.artist or '').strip()} - {track.title.strip()}**. Say hello!"
    msg = Message(thread_id=thread.id, author_id=None, body=body)  # None = system message
    db.session.add(msg)

def _record_match_if_new(u1: int, u2: int, track_id: int) -> bool:
    a, b = _ordered_pair(u1, u2)
    existing = Match.query.filter_by(user_a_id=a, user_b_id=b, track_id=track_id).first()
    if existing:
        return False
    m = Match(user_a_id=a, user_b_id=b, track_id=track_id)
    db.session.add(m)
    return True

def _collect_user_lists_by_track():
    """Optimized for PostgreSQL with proper joins"""
    rows = (
        db.session.query(PlaylistItem.track_id, Playlist.user_id)
        .join(Playlist, PlaylistItem.playlist_id == Playlist.id)
        .all()
    )
    by_track = {}
    for track_id, user_id in rows:
        by_track.setdefault(track_id, set()).add(user_id)
    return {k: list(v) for k, v in by_track.items()}

def count_user_unread_messages(user_id: int) -> int:
    return (
        Message.query.join(Thread, Message.thread_id == Thread.id)
        .filter(
            or_(Thread.user_a_id == user_id, Thread.user_b_id == user_id),
            Message.author_id != user_id,
            Message.is_read == False
        )
        .count()
    )

# =========================
# Follow System Helpers
# =========================
def follow_user(follower_id: int, followed_id: int) -> bool:
    """Follow a user. Returns True if successful, False if already following."""
    if follower_id == followed_id:
        return False
    
    existing = Follow.query.filter_by(follower_id=follower_id, followed_id=followed_id).first()
    if existing:
        return False
    
    follow = Follow(follower_id=follower_id, followed_id=followed_id)
    db.session.add(follow)
    
    # Create notification
    follower = db.session.get(User, follower_id)
    followed = db.session.get(User, followed_id)
    notification = Notification(
        user_id=followed_id,
        type='follow',
        actor_id=follower_id,
        message=f"{follower.display_name} started following you"
    )
    db.session.add(notification)
    
    # Create activity feed entry
    activity = ActivityFeed(
        user_id=follower_id,
        action_type='follow',
        target_user_id=followed_id
    )
    db.session.add(activity)
    
    return True

def unfollow_user(follower_id: int, followed_id: int) -> bool:
    """Unfollow a user. Returns True if successful."""
    follow = Follow.query.filter_by(follower_id=follower_id, followed_id=followed_id).first()
    if not follow:
        return False
    
    db.session.delete(follow)
    return True

def is_following(follower_id: int, followed_id: int) -> bool:
    """Check if user is following another user."""
    follow = Follow.query.filter_by(follower_id=follower_id, followed_id=followed_id).first()
    return follow is not None

def get_following_count(user_id: int) -> int:
    """Get count of users that this user is following."""
    return Follow.query.filter_by(follower_id=user_id).count()

def get_followers_count(user_id: int) -> int:
    """Get count of followers for this user."""
    return Follow.query.filter_by(followed_id=user_id).count()

def get_activity_feed(user_id: int, limit: int = 50) -> list:
    """Get activity feed for a user (their own + people they follow)."""
    # Get IDs of users that current user follows
    following = db.session.query(Follow.followed_id).filter_by(follower_id=user_id).all()
    following_ids = [f[0] for f in following] + [user_id]  # Include own activities
    
    # Get activities from followed users and self
    activities = ActivityFeed.query.filter(
        ActivityFeed.user_id.in_(following_ids)
    ).order_by(ActivityFeed.created_at.desc()).limit(limit).all()
    
    return activities

def log_user_activity(user_id: int, action_type: str, track_id: int = None, 
                      playlist_id: int = None, target_user_id: int = None):
    """Log user activity to the feed."""
    activity = ActivityFeed(
        user_id=user_id,
        action_type=action_type,
        track_id=track_id,
        playlist_id=playlist_id,
        target_user_id=target_user_id
    )
    db.session.add(activity)

def create_notification(user_id: int, notification_type: str, actor_id: int = None,
                        track_id: int = None, playlist_id: int = None, message: str = None):
    """Create a notification for a user."""
    notification = Notification(
        user_id=user_id,
        type=notification_type,
        actor_id=actor_id,
        track_id=track_id,
        playlist_id=playlist_id,
        message=message
    )
    db.session.add(notification)

def get_unread_notification_count(user_id: int) -> int:
    """Get count of unread notifications for a user."""
    return Notification.query.filter_by(user_id=user_id, is_read=False).count()

def get_user_stats(user_id: int) -> UserStats:
    """Get or create user stats."""
    stats = UserStats.query.filter_by(user_id=user_id).first()
    if not stats:
        stats = UserStats(user_id=user_id)
        db.session.add(stats)
        db.session.commit()
    return stats

def get_recommendations_for_user(user_id: int, limit: int = 10) -> list:
    """Get track recommendations based on user's listening history and similar users."""
    user_playlist = get_or_create_default_playlist(user_id)
    user_track_ids = db.session.query(PlaylistItem.track_id).filter_by(playlist_id=user_playlist.id).all()
    user_track_ids = [t[0] for t in user_track_ids]
    
    if not user_track_ids:
        # No history, return random tracks
        return Track.query.order_by(func.random()).limit(limit).all()
    
    # Find users with similar taste (who have many of the same tracks)
    similar_user_scores = {}
    for track_id in user_track_ids:
        other_items = PlaylistItem.query.filter_by(track_id=track_id).all()
        for item in other_items:
            if item.playlist.user_id != user_id:
                similar_user_scores[item.playlist.user_id] = similar_user_scores.get(item.playlist.user_id, 0) + 1
    
    # Get top 5 similar users
    similar_users = sorted(similar_user_scores.items(), key=lambda x: x[1], reverse=True)[:5]
    similar_user_ids = [u[0] for u in similar_users]
    
    # Get tracks from similar users that current user doesn't have
    recommended_tracks = []
    if similar_user_ids:
        recommended_tracks = (
            Track.query.join(PlaylistItem)
            .join(Playlist)
            .filter(
                Playlist.user_id.in_(similar_user_ids),
                ~Track.id.in_(user_track_ids),
                Track.stream_url.isnot(None),
                Track.stream_url != ''
            )
            .order_by(func.random())
            .limit(limit)
            .all()
        )
    
    # Fill remaining slots with random tracks
    remaining = limit - len(recommended_tracks)
    if remaining > 0:
        random_tracks = Track.query.filter(
            ~Track.id.in_(user_track_ids),
            Track.stream_url.isnot(None),
            Track.stream_url != ''
        ).order_by(func.random()).limit(remaining).all()
        recommended_tracks.extend(random_tracks)
    
    return recommended_tracks[:limit]

def get_random_tracks(count=8):
    """Get random tracks from database using PostgreSQL RANDOM(), or return sample data if none exist"""
    # PostgreSQL uses RANDOM() instead of SQLite's RANDOM()
    tracks = Track.query.order_by(func.random()).limit(count).all()
    
    if not tracks:
        # Demo tracks: royalty-free example songs from SoundHelix, labelled as what they are.
        sample_tracks = [
            {
                "title": f"Demo Track {n}",
                "artist": "SoundHelix (demo audio)",
                "id": f"sample{n}",
                "external_id": f"sample{n}",
                "stream_url": f"https://www.soundhelix.com/examples/mp3/SoundHelix-Song-{n}.mp3",
            }
            for n in range(1, 9)
        ]
        return random.sample(sample_tracks, min(count, len(sample_tracks)))
    
    return tracks

# =========================
# Background matcher (5 min)
# =========================
def overlap_matcher_loop():
    interval = int(os.environ.get("MATCH_INTERVAL_SECONDS", "300"))
    time.sleep(5)
    while True:
        try:
            with app.app_context():
                by_track = _collect_user_lists_by_track()
                for track_id, user_ids in by_track.items():
                    if len(user_ids) < 2:
                        continue
                    track = db.session.get(Track, track_id)
                    if not track:
                        continue
                    for u1, u2 in combinations(sorted(user_ids), 2):
                        created = _record_match_if_new(u1, u2, track_id)
                        if created:
                            _system_notify_pair_about_track(u1, u2, track)
                db.session.commit()
        except Exception as e:
            print(f"[matcher] error: {e}")
            db.session.rollback()
        time.sleep(interval)

def start_matcher_thread():
    if os.environ.get("DISABLE_MATCHER") == "1":
        print("[matcher] disabled")
        return
    t = threading.Thread(target=overlap_matcher_loop, name="overlap-matcher", daemon=True)
    t.start()
    print("[matcher] started")

# =========================
# Routes
# =========================
@app.route("/")
def home():
    if current_user.is_authenticated:
        random_tracks = get_random_tracks(8)
        return render_template("home.html", random_tracks=random_tracks)
    return render_template("landing.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("home"))
    
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        display_name = request.form.get("display_name", "").strip()
        password = request.form.get("password", "").strip()
        
        if not email or not display_name or not password:
            flash("All fields are required.", "danger")
            return render_template("register.html")
        
        if User.query.filter_by(email=email).first():
            flash("Email already registered.", "danger")
            return render_template("register.html")
        
        user = User(email=email, display_name=display_name)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        
        login_user(user)
        flash("Registration successful!", "success")
        return redirect(url_for("home"))
    
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("home"))
    
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "").strip()
        user = User.query.filter_by(email=email).first()
        
        if user and user.check_password(password):
            login_user(user)
            flash("Welcome back!", "success")
            return redirect(url_for("home"))
        flash("Invalid credentials.", "danger")
    
    return render_template("login.html")

@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("Logged out.", "info")
    return redirect(url_for("home"))

@app.route("/search", methods=["GET", "POST"])
@login_required
def search():
    """Search Mail.ru by song name/artist, or (mode=lyrics) find songs from a line of their words."""
    results, q, mode, lyric_matches, searched_words, corrections, skipped = [], "", "name", [], [], 0, []
    lyrics_enabled = lyrics_library.is_available(db.engine)
    if request.method == "POST":
        q = request.form.get("q", "").strip()
        mode = "lyrics" if request.form.get("mode") == "lyrics" else "name"
        if q and mode == "lyrics" and lyrics_enabled:
            try:
                found = lyrics_library.search(db.engine, q)
                lyric_matches = found["matches"]
                searched_words = found["searched_words"]
                corrections = found["corrections"]
                skipped = found["skipped"]
            except Exception as e:
                print(f"[Lyrics] search failed: {e}")
                flash("Lyrics search is unavailable right now. Showing a normal search instead.", "warning")
            if lyric_matches:
                flash("Songs with these words. Tap one to find it.", "success")
            # Also run a normal search: Mail.ru often matches words that are in the title
            results = get_songs(q)
            if not lyric_matches and not results:
                flash("No songs found with these words. Try a different line, like the chorus.", "info")
        elif q:
            results = get_songs(q)
            if mode == "lyrics" and not lyrics_enabled:
                flash("The lyrics library is empty so far, so this searched song names only.", "info")
            if not results:
                flash("No songs found. Try a different search term.", "info")
            else:
                flash(f"Found {len(results)} song(s).", "success")
    return render_template(
        "search.html", results=results, q=q, mode=mode, lyric_matches=lyric_matches,
        searched_words=searched_words, corrections=corrections, skipped=skipped,
        hum_enabled=hum_recognition.is_configured(), lyrics_enabled=lyrics_enabled,
    )


# =========================
# Hum to search
# =========================
HUM_MAX_BYTES = 2 * 1024 * 1024  # ~60 s of 16 kHz mono WAV; real clips are ~10 s
HUM_DAILY_LIMIT = int(os.environ.get("HUM_DAILY_LIMIT", "30"))
_hum_usage = {}  # (user_id, date) -> count; resets on restart, keeps paid API usage in check
_hum_usage_lock = threading.Lock()


@app.route("/api/hum", methods=["POST"])
@login_required
def api_hum():
    """Identify a hummed/sung/whistled tune. Returns up to 5 guesses, best first."""
    if not hum_recognition.is_configured():
        return jsonify({"ok": False, "error": "Hum search is not set up yet (missing ACRCloud keys)."}), 503

    audio = request.files.get("audio")
    if not audio:
        return jsonify({"ok": False, "error": "No recording received."}), 400
    audio_bytes = audio.read(HUM_MAX_BYTES + 1)
    if len(audio_bytes) > HUM_MAX_BYTES:
        return jsonify({"ok": False, "error": "Recording is too long. Hum for about 10 seconds."}), 413
    if len(audio_bytes) < 1000:
        return jsonify({"ok": False, "error": "Recording is too short. Hold the button and hum for a few seconds."}), 400

    key = (current_user.id, datetime.utcnow().date())
    with _hum_usage_lock:
        if _hum_usage.get(key, 0) >= HUM_DAILY_LIMIT:
            return jsonify({"ok": False, "error": f"Daily limit of {HUM_DAILY_LIMIT} hum searches reached. Try again tomorrow."}), 429
        _hum_usage[key] = _hum_usage.get(key, 0) + 1

    try:
        matches = hum_recognition.identify(audio_bytes)
    except hum_recognition.HumRecognitionError as e:
        print(f"[Hum] {e}")
        return jsonify({"ok": False, "error": str(e)}), 502

    return jsonify({"ok": True, "matches": matches})

@app.route("/api/stream/<track_id>")
@login_required
def stream_track(track_id):
    """Get stream URL for a track (returns JSON with stream URL)"""
    # Try to find track by database ID first (int)
    try:
        track_id_int = int(track_id)
        track = db.session.get(Track, track_id_int)
        if track and track.stream_url:
            return jsonify({
                "ok": True,
                "track_id": track_id,
                "stream_url": track.stream_url
            })
    except (ValueError, TypeError):
        pass
    
    # If not found by ID, search by external_id (string from search results)
    track = Track.query.filter_by(external_id=track_id).first()
    if track and track.stream_url:
        return jsonify({
            "ok": True,
            "track_id": track_id,
            "stream_url": track.stream_url
        })
    
    # Track not in database - return the external_id as stream URL directly
    # This handles search results that haven't been added to DB yet
    return jsonify({
        "ok": True,
        "track_id": track_id,
        "stream_url": f"https://moosic.my.mail.ru/file/{track_id}.mp3"
    })

@app.route("/playlist")
@login_required
def playlist():
    per_page = 12
    page = request.args.get("page", 1, type=int)

    pl = get_or_create_default_playlist(current_user.id)

    query = (
        db.session.query(PlaylistItem, Track)
        .join(Track, PlaylistItem.track_id == Track.id)
        .filter(PlaylistItem.playlist_id == pl.id)
        .order_by(PlaylistItem.added_at.desc())
    )

    pagination = query.paginate(page=page, per_page=per_page, error_out=False)
    items = pagination.items

    return render_template("playlist.html", items=items, pagination=pagination)

@app.route("/api/add_track", methods=["POST"])
@login_required
def api_add_track():
    try:
        data = request.get_json(force=True, silent=True) or {}
        required = ["external_id", "title"]
        if not all(k in data for k in required):
            return jsonify({"ok": False, "error": "Missing required track fields"}), 400

        external_id = str(data.get("external_id")).strip()
        title = str(data.get("title")).strip()
        artist = (data.get("artist") or "").strip() or None
        source_url = (data.get("source_url") or "").strip() or None
        stream_url = (data.get("stream_url") or "").strip() or None

        track = Track.query.filter_by(external_id=external_id).first()
        if not track:
            track = Track(
                external_id=external_id,
                title=title,
                artist=artist,
                source_url=source_url,
                stream_url=stream_url,
            )
            db.session.add(track)
            db.session.flush()

        playlist = get_or_create_default_playlist(current_user.id)

        existing = PlaylistItem.query.filter_by(
            playlist_id=playlist.id, track_id=track.id
        ).first()
        if existing:
            return jsonify({"ok": True, "already": True, "track_id": track.id})

        db.session.add(PlaylistItem(playlist_id=playlist.id, track_id=track.id))
        db.session.commit()

        # Grow the lyrics library: fetch this song's lyrics from LRCLIB in the background
        lyrics_library.fetch_lyrics_in_background(app, db.engine, track.title, track.artist or "")

        # IMMEDIATE MATCHING: Check if other users have this track
        print(f"[Matching] User {current_user.id} added track {track.id}")

        # Find all OTHER users who have this track
        other_user_playlists = (
            db.session.query(Playlist.user_id)
            .join(PlaylistItem, PlaylistItem.playlist_id == Playlist.id)
            .filter(
                PlaylistItem.track_id == track.id,
                Playlist.user_id != current_user.id  # EXCLUDE current user!
            )
            .distinct()
            .all()
        )

        other_user_ids = [user_id for (user_id,) in other_user_playlists]

        if other_user_ids:
            print(f"[Matching] Found {len(other_user_ids)} other user(s) with same track")

            # Create matches and notifications for each other user
            for other_user_id in other_user_ids:
                created = _record_match_if_new(current_user.id, other_user_id, track.id)
                if created:
                    _system_notify_pair_about_track(current_user.id, other_user_id, track)
                    print(f"[Matching] ✅ Matched user {current_user.id} with user {other_user_id}")

            db.session.commit()
        else:
            print(f"[Matching] No other users have this track yet")

        return jsonify({"ok": True, "track_id": track.id, "playlist_id": playlist.id})
    except Exception as e:
        db.session.rollback()
        print("❌ Add track error:", e)
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/remove_track", methods=["POST"])
@login_required
def api_remove_track():
    data = request.get_json(force=True, silent=True) or {}
    track_id = data.get("track_id")
    if not track_id:
        return jsonify({"ok": False, "error": "Missing track_id"}), 400

    pl = get_or_create_default_playlist(current_user.id)
    item = PlaylistItem.query.filter_by(playlist_id=pl.id, track_id=track_id).first()
    if not item:
        return jsonify({"ok": False, "error": "Track not found in playlist"}), 404

    db.session.delete(item)
    db.session.commit()
    return jsonify({"ok": True})

@app.route("/api/unread_count")
@login_required
def api_unread_count():
    """Get count of unread messages for current user"""
    count = count_user_unread_messages(current_user.id)
    return jsonify({"count": count})

@app.route("/api/update_activity", methods=["POST"])
@login_required
def api_update_activity():
    """Update user's activity - what they're currently listening to"""
    try:
        data = request.get_json(force=True, silent=True) or {}
        track_id = data.get("track_id")

        # Get or create user activity record
        activity = UserActivity.query.filter_by(user_id=current_user.id).first()

        if not activity:
            activity = UserActivity(user_id=current_user.id)
            db.session.add(activity)

        # Update activity
        activity.last_seen = datetime.utcnow()
        activity.current_track_id = track_id
        activity.started_playing_at = datetime.utcnow() if track_id else None

        db.session.commit()

        return jsonify({"ok": True})
    except Exception as e:
        db.session.rollback()
        print(f"[Activity] Error updating activity: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/messages/<int:thread_id>")
@login_required
def api_get_messages(thread_id):
    """Get messages for a thread (for real-time updates)"""
    t = db.session.get(Thread, thread_id)
    if not t:
        return jsonify({"ok": False, "error": "Thread not found"}), 404
    if current_user.id not in (t.user_a_id, t.user_b_id):
        return jsonify({"ok": False, "error": "Access denied"}), 403
    
    # Get messages after a certain ID (for polling)
    after_id = request.args.get('after_id', 0, type=int)
    msgs = Message.query.filter(
        Message.thread_id == thread_id,
        Message.id > after_id
    ).order_by(Message.created_at.asc()).all()
    
    # Mark messages as read
    for m in msgs:
        if m.author_id not in (None, current_user.id) and not m.is_read:
            m.is_read = True
    db.session.commit()
    
    # Get other user info
    other_id = t.user_b_id if t.user_a_id == current_user.id else t.user_a_id
    other = db.session.get(User, other_id)
    
    messages_data = []
    for m in msgs:
        messages_data.append({
            "id": m.id,
            "author_id": m.author_id,
            "author_name": "System" if m.author_id is None else (current_user.display_name if m.author_id == current_user.id else other.display_name),
            "body": m.body,
            "created_at": m.created_at.strftime('%b %d, %Y at %I:%M %p'),
            "is_mine": m.author_id == current_user.id
        })
    
    return jsonify({"ok": True, "messages": messages_data})

@app.route("/messages")
@login_required
def messages():
    threads = Thread.query.filter(
        or_(Thread.user_a_id == current_user.id, Thread.user_b_id == current_user.id)
    ).all()
    decorated = []
    for t in threads:
        other_id = t.user_b_id if t.user_a_id == current_user.id else t.user_a_id
        other = db.session.get(User, other_id)
        last_msg = Message.query.filter_by(thread_id=t.id).order_by(Message.created_at.desc()).first()
        decorated.append((t, other, last_msg))
    return render_template("messages.html", threads=decorated)

@app.route("/online")
@login_required
def online_users():
    """Show top 15 online users and what they're listening to"""
    from datetime import timedelta

    # Consider users online if they were active in the last 15 minutes
    online_threshold = datetime.utcnow() - timedelta(minutes=15)

    # Get top 15 active users with their current tracks
    online_activities = (
        UserActivity.query
        .filter(UserActivity.last_seen >= online_threshold)
        .order_by(UserActivity.last_seen.desc())
        .limit(15)
        .all()
    )

    # Prepare data for template
    online_data = []
    for activity in online_activities:
        user = db.session.get(User, activity.user_id)
        if user and user.id != current_user.id:  # Don't show current user
            track = None
            if activity.current_track_id:
                track = db.session.get(Track, activity.current_track_id)

            # Calculate how long ago they were active
            time_diff = datetime.utcnow() - activity.last_seen
            if time_diff.total_seconds() < 60:
                last_seen_text = "Just now"
            elif time_diff.total_seconds() < 3600:
                minutes = int(time_diff.total_seconds() / 60)
                last_seen_text = f"{minutes} min ago"
            else:
                hours = int(time_diff.total_seconds() / 3600)
                last_seen_text = f"{hours} hr ago"

            online_data.append({
                'user': user,
                'track': track,
                'last_seen': last_seen_text,
                'is_playing': activity.current_track_id is not None
            })

    return render_template("online.html", online_users=online_data, is_following=is_following)

@app.route("/messages/<int:thread_id>", methods=["GET", "POST"])
@login_required
def thread(thread_id):
    t = db.session.get(Thread, thread_id)
    if not t:
        abort(404)
    if current_user.id not in (t.user_a_id, t.user_b_id):
        abort(403)

    if request.method == "POST":
        body = (request.form.get("body") or "").strip()
        if body:
            db.session.add(Message(thread_id=t.id, author_id=current_user.id, body=body))
            db.session.commit()
            return redirect(url_for("thread", thread_id=t.id))

    msgs = Message.query.filter_by(thread_id=t.id).order_by(Message.created_at.asc()).all()

    for m in msgs:
        if m.author_id not in (None, current_user.id) and not m.is_read:
            m.is_read = True
    db.session.commit()

    other_id = t.user_b_id if t.user_a_id == current_user.id else t.user_a_id
    other = db.session.get(User, other_id)
    return render_template("thread.html", other=other, messages=msgs, thread=t)

# =========================
# Follow System Routes
# =========================

@app.route("/api/follow/<int:user_id>", methods=["POST"])
@login_required
def api_follow_user(user_id):
    """Follow a user"""
    if user_id == current_user.id:
        return jsonify({"ok": False, "error": "Cannot follow yourself"}), 400
    
    followed = db.session.get(User, user_id)
    if not followed:
        return jsonify({"ok": False, "error": "User not found"}), 404
    
    success = follow_user(current_user.id, user_id)
    if success:
        db.session.commit()
        return jsonify({"ok": True, "message": f"You are now following {followed.display_name}"})
    else:
        return jsonify({"ok": False, "error": "Already following this user"}), 400

@app.route("/api/unfollow/<int:user_id>", methods=["POST"])
@login_required
def api_unfollow_user(user_id):
    """Unfollow a user"""
    success = unfollow_user(current_user.id, user_id)
    if success:
        db.session.commit()
        return jsonify({"ok": True, "message": "Unfollowed successfully"})
    else:
        return jsonify({"ok": False, "error": "Not following this user"}), 400

@app.route("/api/is-following/<int:user_id>")
@login_required
def api_is_following(user_id):
    """Check if current user is following another user"""
    return jsonify({"ok": True, "following": is_following(current_user.id, user_id)})

@app.route("/api/followers/<int:user_id>")
@login_required
def api_get_followers(user_id):
    """Get list of followers for a user"""
    followers = Follow.query.filter_by(followed_id=user_id).all()
    follower_data = []
    for f in followers:
        follower = db.session.get(User, f.follower_id)
        follower_data.append({
            "id": follower.id,
            "display_name": follower.display_name,
            "email": follower.email
        })
    return jsonify({"ok": True, "followers": follower_data, "count": len(follower_data)})

@app.route("/api/following/<int:user_id>")
@login_required
def api_get_following(user_id):
    """Get list of users that this user is following"""
    following = Follow.query.filter_by(follower_id=user_id).all()
    following_data = []
    for f in following:
        followed = db.session.get(User, f.followed_id)
        following_data.append({
            "id": followed.id,
            "display_name": followed.display_name,
            "email": followed.email
        })
    return jsonify({"ok": True, "following": following_data, "count": len(following_data)})

# =========================
# Activity Feed Routes
# =========================

@app.route("/feed")
@login_required
def activity_feed():
    """Activity feed page - see what your followed users are listening to"""
    activities = get_activity_feed(current_user.id, limit=50)
    
    # Get follow stats
    following_count = get_following_count(current_user.id)
    followers_count = get_followers_count(current_user.id)
    
    # Get all users for follow suggestions
    all_users = User.query.filter(User.id != current_user.id).limit(20).all()
    
    # Prepare activity data with track and user info
    activity_data = []
    for activity in activities:
        user = db.session.get(User, activity.user_id)
        track = None
        if activity.track_id:
            track = db.session.get(Track, activity.track_id)
        
        target_user = None
        if activity.target_user_id:
            target_user = db.session.get(User, activity.target_user_id)
        
        activity_data.append({
            'activity': activity,
            'user': user,
            'track': track,
            'target_user': target_user
        })
    
    return render_template("feed.html",
                          activities=activity_data,
                          following_count=following_count,
                          followers_count=followers_count,
                          suggested_users=all_users,
                          is_following=is_following)

@app.route("/api/activity-feed")
@login_required
def api_activity_feed():
    """Get activity feed as JSON (for real-time updates)"""
    activities = get_activity_feed(current_user.id, limit=20)
    
    feed_data = []
    for activity in activities:
        user = db.session.get(User, activity.user_id)
        track = None
        if activity.track_id:
            track = db.session.get(Track, activity.track_id)
        
        feed_data.append({
            "id": activity.id,
            "action_type": activity.action_type,
            "created_at": activity.created_at.strftime('%b %d, %Y at %I:%M %p'),
            "user": {
                "id": user.id,
                "display_name": user.display_name
            },
            "track": {
                "id": track.id,
                "title": track.title,
                "artist": track.artist
            } if track else None
        })
    
    return jsonify({"ok": True, "activities": feed_data})

# =========================
# Notifications Routes
# =========================

@app.route("/api/notifications")
@login_required
def api_get_notifications():
    """Get unread notifications"""
    notifications = Notification.query.filter_by(
        user_id=current_user.id, 
        is_read=False
    ).order_by(Notification.created_at.desc()).limit(20).all()
    
    notif_data = []
    for n in notifications:
        actor = db.session.get(User, n.actor_id) if n.actor_id else None
        notif_data.append({
            "id": n.id,
            "type": n.type,
            "message": n.message,
            "created_at": n.created_at.strftime('%b %d, %Y at %I:%M %p'),
            "actor": {
                "id": actor.id,
                "display_name": actor.display_name
            } if actor else None
        })
    
    return jsonify({"ok": True, "notifications": notif_data, "count": len(notif_data)})

@app.route("/api/notifications/count")
@login_required
def api_notifications_count():
    """Get unread notification count"""
    count = get_unread_notification_count(current_user.id)
    return jsonify({"ok": True, "count": count, "notification_count": count})

@app.route("/api/notifications/mark-read", methods=["POST"])
@login_required
def api_mark_notifications_read():
    """Mark all notifications as read"""
    Notification.query.filter_by(
        user_id=current_user.id, 
        is_read=False
    ).update({"is_read": True})
    db.session.commit()
    return jsonify({"ok": True})

@app.route("/notifications")
@login_required
def notifications_page():
    """Notifications page"""
    notifications = Notification.query.filter_by(
        user_id=current_user.id
    ).order_by(Notification.created_at.desc()).limit(50).all()
    
    return render_template("notifications.html", notifications=notifications)

# =========================
# User Stats & Profile Routes
# =========================

@app.route("/profile/<int:user_id>")
@login_required
def user_profile(user_id):
    """User profile page with stats and music taste"""
    user = db.session.get(User, user_id)
    if not user:
        abort(404)
    
    stats = get_user_stats(user_id)
    following_count = get_following_count(user_id)
    followers_count = get_followers_count(user_id)
    is_following_current = is_following(current_user.id, user_id)
    
    # Get user's playlists
    playlists = Playlist.query.filter_by(user_id=user_id).limit(10).all()
    
    # Get recent activity
    recent_activities = ActivityFeed.query.filter_by(
        user_id=user_id
    ).order_by(ActivityFeed.created_at.desc()).limit(10).all()
    
    return render_template("profile.html", 
                          user=user, 
                          stats=stats,
                          following_count=following_count,
                          followers_count=followers_count,
                          is_following=is_following_current,
                          playlists=playlists,
                          recent_activities=recent_activities)

@app.route("/api/user-stats")
@login_required
def api_user_stats():
    """Get current user's stats"""
    stats = get_user_stats(current_user.id)
    
    # Calculate additional stats
    user_playlist = get_or_create_default_playlist(current_user.id)
    total_tracks = PlaylistItem.query.filter_by(playlist_id=user_playlist.id).count()
    
    return jsonify({
        "ok": True,
        "stats": {
            "total_listening_time": stats.total_listening_time,
            "total_tracks_played": stats.total_tracks_played,
            "total_playlists": total_tracks,
            "favorite_artist": stats.favorite_artist,
            "top_energy_level": stats.top_energy_level,
            "top_mood": stats.top_mood
        }
    })

@app.route("/api/update-stats", methods=["POST"])
@login_required
def api_update_stats():
    """Update user stats after listening to a track"""
    data = request.get_json(force=True, silent=True) or {}
    track_id = data.get("track_id")
    duration = data.get("duration", 0)  # in seconds
    
    stats = get_user_stats(current_user.id)
    stats.total_tracks_played += 1
    stats.total_listening_time += int(duration / 60)  # convert to minutes
    
    # Update based on track attributes
    if track_id:
        track = db.session.get(Track, track_id)
        if track:
            # Update favorite artist (most played)
            # This is simplified - in production you'd query the most played
            stats.favorite_artist = track.artist
            
            # Update top energy level
            if track.energy_level:
                stats.top_energy_level = track.energy_level
            
            # Update top mood
            if track.mood:
                stats.top_mood = track.mood
    
    stats.last_updated = datetime.utcnow()
    db.session.commit()
    
    return jsonify({"ok": True})

# =========================
# Recommendations Routes
# =========================

@app.route("/api/recommendations")
@login_required
def api_recommendations():
    """Get track recommendations for current user"""
    limit = request.args.get('limit', 10, type=int)
    recommendations = get_recommendations_for_user(current_user.id, limit)
    
    rec_data = []
    for track in recommendations:
        rec_data.append({
            "id": track.id,
            "title": track.title,
            "artist": track.artist,
            "stream_url": track.stream_url
        })
    
    return jsonify({"ok": True, "recommendations": rec_data})

@app.route("/recommendations")
@login_required
def recommendations_page():
    """Recommendations page - discover new music based on your taste"""
    recommendations = get_recommendations_for_user(current_user.id, limit=20)
    return render_template("recommendations.html", recommendations=recommendations)

# =========================
# Vibe Flow Feature
# =========================

def calculate_flow_score(track1, track2):
    """
    Calculate how well two tracks flow together
    Returns score from 0-100
    Works even if tracks don't have energy/tempo/mood attributes
    """
    score = 50  # Base score

    # Same artist bonus (always works)
    if track1.artist and track2.artist:
        if track1.artist.lower().strip() == track2.artist.lower().strip():
            score += 25

    # Energy level compatibility (closer = better)
    if hasattr(track1, 'energy_level') and hasattr(track2, 'energy_level') and track1.energy_level and track2.energy_level:
        energy_diff = abs(track1.energy_level - track2.energy_level)
        if energy_diff <= 1:
            score += 20
        elif energy_diff <= 2:
            score += 10
        elif energy_diff >= 5:
            score -= 15

    # Tempo compatibility
    if hasattr(track1, 'tempo') and hasattr(track2, 'tempo') and track1.tempo and track2.tempo:
        tempo_map = {'slow': 1, 'medium': 2, 'fast': 3}
        tempo1 = tempo_map.get(track1.tempo.lower(), 2)
        tempo2 = tempo_map.get(track2.tempo.lower(), 2)
        tempo_diff = abs(tempo1 - tempo2)

        if tempo_diff == 0:
            score += 15
        elif tempo_diff == 1:
            score += 5
        else:
            score -= 10

    # Mood compatibility
    if hasattr(track1, 'mood') and hasattr(track2, 'mood') and track1.mood and track2.mood:
        compatible_moods = {
            'happy': ['happy', 'energetic', 'party'],
            'sad': ['sad', 'calm', 'melancholy'],
            'energetic': ['energetic', 'happy', 'party', 'workout'],
            'calm': ['calm', 'relaxing', 'sad'],
            'party': ['party', 'energetic', 'happy'],
            'romantic': ['romantic', 'calm', 'happy'],
        }

        mood1 = track1.mood.lower() if track1.mood else ''
        mood2 = track2.mood.lower() if track2.mood else ''

        if mood1 and mood2:
            if mood1 == mood2:
                score += 20
            elif mood2 in compatible_moods.get(mood1, []):
                score += 10

    # Add some randomness for variety
    score += random.randint(-5, 5)

    # Ensure score is within 0-100
    return max(0, min(100, score))

def find_next_tracks(current_track_id, exclude_ids=None, limit=5):
    """
    Find tracks that flow well after the current track from ALL database tracks
    Returns list of (track, flow_score) tuples
    """
    current_track = db.session.get(Track, current_track_id)
    if not current_track:
        return []

    exclude_ids = exclude_ids or []
    exclude_ids.append(current_track_id)

    # Get candidate tracks from ENTIRE database (increased limit for more variety)
    candidates = Track.query.filter(
        ~Track.id.in_(exclude_ids),
        Track.stream_url.isnot(None),
        Track.stream_url != ''
    ).order_by(func.random()).limit(100).all()

    # If we don't have enough candidates, get more
    if len(candidates) < limit:
        candidates = Track.query.filter(
            Track.stream_url.isnot(None),
            Track.stream_url != ''
        ).order_by(func.random()).limit(100).all()

    # Calculate flow scores
    scored_tracks = []
    for track in candidates:
        if track.id not in exclude_ids:
            score = calculate_flow_score(current_track, track)
            scored_tracks.append((track, score))

    # Sort by score (highest first) and return top matches
    scored_tracks.sort(key=lambda x: x[1], reverse=True)
    return scored_tracks[:limit]

def generate_flow_reason(score, track):
    """Generate human-readable reason for the suggestion"""
    if score >= 80:
        return "Perfect flow! 🔥"
    elif score >= 70:
        return "Great match 🎵"
    elif score >= 60:
        return "Smooth transition ✨"
    elif score >= 50:
        return "Good vibe 👍"
    else:
        return "Interesting choice 🎲"

@app.route("/vibe-flow")
@login_required
def vibe_flow():
    """Main Vibe Flow page - provides tracks from entire database for variety"""
    # Get mix of user's playlist tracks AND random tracks from database
    user_playlist = get_or_create_default_playlist(current_user.id)

    # Get some tracks from user's playlist (up to 10)
    playlist_items = PlaylistItem.query.filter_by(
        playlist_id=user_playlist.id
    ).join(Track).filter(
        Track.stream_url.isnot(None),
        Track.stream_url != ''
    ).limit(10).all()

    playlist_tracks = [item.track for item in playlist_items]

    # Get random tracks from entire database for variety (up to 20)
    all_tracks = Track.query.filter(
        Track.stream_url.isnot(None),
        Track.stream_url != ''
    ).order_by(func.random()).limit(20).all()

    # Combine and deduplicate
    seen_ids = set()
    starting_tracks = []

    # Add playlist tracks first
    for track in playlist_tracks:
        if track.id not in seen_ids:
            starting_tracks.append(track)
            seen_ids.add(track.id)

    # Add random tracks to fill up to 20
    for track in all_tracks:
        if track.id not in seen_ids and len(starting_tracks) < 20:
            starting_tracks.append(track)
            seen_ids.add(track.id)

    # If still no tracks, use sample data
    if not starting_tracks:
        starting_tracks = get_random_tracks(20)

    return render_template("vibe_flow.html", starting_tracks=starting_tracks)

@app.route("/api/flow/start", methods=["POST"])
@login_required
def api_flow_start():
    """Start a new flow with a track"""
    data = request.get_json(force=True, silent=True) or {}
    track_id = data.get("track_id")
    
    if not track_id:
        return jsonify({"ok": False, "error": "Missing track_id"}), 400
    
    track = db.session.get(Track, track_id)
    if not track:
        return jsonify({"ok": False, "error": "Track not found"}), 404
    
    return jsonify({
        "ok": True,
        "track": {
            "id": track.id,
            "title": track.title,
            "artist": track.artist,
            "stream_url": track.stream_url,
            "energy_level": track.energy_level,
            "tempo": track.tempo,
            "mood": track.mood
        }
    })

@app.route("/api/flow/next", methods=["POST"])
@login_required
def api_flow_next():
    """Get next track suggestions based on current track from database"""
    data = request.get_json(force=True, silent=True) or {}
    current_track_id = data.get("current_track_id")
    exclude_ids = data.get("exclude_ids", [])

    if not current_track_id:
        return jsonify({"ok": False, "error": "Missing current_track_id"}), 400

    # Log for debugging
    print(f"[Vibe Flow] Finding suggestions for track {current_track_id}")
    print(f"[Vibe Flow] Excluding {len(exclude_ids)} tracks")

    # Find next tracks from database
    suggestions = find_next_tracks(current_track_id, exclude_ids, limit=3)

    if not suggestions:
        # Count total available tracks
        total_tracks = Track.query.filter(
            Track.stream_url.isnot(None),
            Track.stream_url != ''
        ).count()
        print(f"[Vibe Flow] No suggestions found. Total tracks in DB: {total_tracks}")
        return jsonify({
            "ok": True,
            "suggestions": [],
            "message": f"No more suggestions available. Database has {total_tracks} tracks total."
        })
    
    # Format suggestions
    formatted_suggestions = []
    for track, score in suggestions:
        formatted_suggestions.append({
            "track": {
                "id": track.id,
                "title": track.title,
                "artist": track.artist,
                "stream_url": track.stream_url,
                "energy_level": track.energy_level,
                "tempo": track.tempo,
                "mood": track.mood
            },
            "flow_score": score,
            "reason": generate_flow_reason(score, track)
        })
        print(f"[Vibe Flow] Suggesting: {track.title} by {track.artist} (score: {score})")

    print(f"[Vibe Flow] Returning {len(formatted_suggestions)} suggestions")
    return jsonify({"ok": True, "suggestions": formatted_suggestions})

@app.route("/api/flow/save", methods=["POST"])
@login_required
def api_flow_save():
    """Save the flow as a new playlist"""
    data = request.get_json(force=True, silent=True) or {}
    playlist_name = data.get("name", "My Vibe Flow")
    track_ids = data.get("track_ids", [])
    
    if not track_ids:
        return jsonify({"ok": False, "error": "No tracks to save"}), 400
    
    # Create new playlist
    try:
        playlist = Playlist(user_id=current_user.id, name=playlist_name)
        db.session.add(playlist)
        db.session.flush()
        
        # Add tracks to playlist
        for track_id in track_ids:
            item = PlaylistItem(playlist_id=playlist.id, track_id=track_id)
            db.session.add(item)
        
        db.session.commit()
        
        return jsonify({
            "ok": True,
            "playlist_id": playlist.id,
            "message": f"Saved as '{playlist_name}'"
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({"ok": False, "error": str(e)}), 500


# =========================
# CLI
# =========================
@app.cli.command("init-db")
def init_db():
    """Initialize the database with all tables"""
    db.create_all()
    lyrics_library.ensure_schema(db.engine)
    print("✅ Database initialized with all tables and indexes.")


@app.cli.command("lyrics-seed")
@click.argument("queries", nargs=-1, required=True)
@click.option("--max", "max_songs", default=20, show_default=True, help="Songs to store per query.")
def lyrics_seed(queries, max_songs):
    """Load lyrics from LRCLIB for artists or songs, e.g.: flask --app app lyrics-seed "Аллегрова" "Кино" """
    if not lyrics_library.ensure_schema(db.engine):
        raise click.ClickException("The lyrics library needs PostgreSQL.")
    for q in queries:
        try:
            added = lyrics_library.seed_from_lrclib(db.engine, q, max_songs)
            print(f"{q}: {added} new song(s)")
        except Exception as e:
            print(f"{q}: failed ({e})")
    print(f"Library now has {lyrics_library.song_count(db.engine, max_age=0):,} songs.")


@app.cli.command("import-lyrics")
@click.argument("sqlite_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--cyrillic-only", is_flag=True, help="Only songs whose lyrics contain Cyrillic letters.")
@click.option("--limit", type=int, default=None, help="Stop after this many songs (for a trial run).")
def import_lyrics(sqlite_path, cyrillic_only, limit):
    """Import lyrics from an unpacked LRCLIB database dump (.sqlite3)."""
    if not lyrics_library.ensure_schema(db.engine):
        raise click.ClickException("The lyrics library needs PostgreSQL.")
    added = lyrics_library.import_lrclib_dump(db.engine, sqlite_path, cyrillic_only=cyrillic_only, limit=limit)
    print(f"Imported {added:,} new song(s). Library now has {lyrics_library.song_count(db.engine, max_age=0):,} songs.")


@app.cli.command("lyrics-stats")
def lyrics_stats():
    """Show how many songs the lyrics library has."""
    if not lyrics_library.ensure_schema(db.engine):
        raise click.ClickException("The lyrics library needs PostgreSQL.")
    print(f"Lyrics library: {lyrics_library.song_count(db.engine, max_age=0):,} songs.")

@app.cli.command("drop-db")
def drop_db():
    """Drop all database tables (use with caution!)"""
    if input("Are you sure? This will delete all data! (yes/no): ").lower() == "yes":
        db.drop_all()
        print("✅ Database tables dropped.")
    else:
        print("❌ Cancelled.")

# =========================
# Main
# =========================
if __name__ == "__main__":
    with app.app_context():
        db.create_all()
        lyrics_library.ensure_schema(db.engine)
    # In debug mode the reloader runs this file twice; start the matcher only in the serving process.
    if not DEBUG or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        start_matcher_thread()
    app.run(
        debug=DEBUG,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
    )