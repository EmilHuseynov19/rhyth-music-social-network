"""
Mobile API Endpoints for Rhyth Flutter App

Add these endpoints to your Flask app.py for mobile app support.
Also add to your requirements.txt:
    flask-cors
    pyjwt

Usage:
    1. Add 'from mobile_api import register_mobile_routes' at the top of app.py
    2. Call 'register_mobile_routes(app, db)' after creating the app
    3. Or simply copy these routes into app.py
"""

import jwt
import os
from datetime import datetime, timedelta
from functools import wraps
from flask import request, jsonify, g
from flask_cors import CORS

# JWT Configuration
JWT_SECRET = os.environ.get("JWT_SECRET", "your-jwt-secret-change-in-production")
JWT_EXPIRY_HOURS = 24 * 7  # 7 days


def register_mobile_routes(app, db):
    """Register all mobile API routes with the Flask app"""

    # Enable CORS for mobile app
    CORS(app, resources={r"/api/*": {"origins": "*"}}, supports_credentials=True)

    # Import models from main app
    from app import (
        User, Track, Playlist, PlaylistItem, Thread, Message,
        Match, UserActivity, get_or_create_default_playlist,
        get_or_create_thread, _record_match_if_new, _system_notify_pair_about_track,
        get_songs, get_random_tracks
    )

    def generate_token(user_id):
        """Generate JWT token for user"""
        payload = {
            'user_id': user_id,
            'exp': datetime.utcnow() + timedelta(hours=JWT_EXPIRY_HOURS),
            'iat': datetime.utcnow()
        }
        return jwt.encode(payload, JWT_SECRET, algorithm='HS256')

    def token_required(f):
        """Decorator to require valid JWT token"""
        @wraps(f)
        def decorated(*args, **kwargs):
            token = None

            # Get token from header
            if 'Authorization' in request.headers:
                auth_header = request.headers['Authorization']
                if auth_header.startswith('Bearer '):
                    token = auth_header[7:]

            if not token:
                return jsonify({'ok': False, 'error': 'Token is missing'}), 401

            try:
                payload = jwt.decode(token, JWT_SECRET, algorithms=['HS256'])
                g.current_user = db.session.get(User, payload['user_id'])
                if not g.current_user:
                    return jsonify({'ok': False, 'error': 'User not found'}), 401
            except jwt.ExpiredSignatureError:
                return jsonify({'ok': False, 'error': 'Token has expired'}), 401
            except jwt.InvalidTokenError:
                return jsonify({'ok': False, 'error': 'Invalid token'}), 401

            return f(*args, **kwargs)
        return decorated

    # =========================
    # Authentication Endpoints
    # =========================

    @app.route('/api/auth/login', methods=['POST'])
    def api_auth_login():
        """Login and get JWT token"""
        try:
            data = request.get_json(force=True, silent=True) or {}
            email = (data.get('email') or '').strip().lower()
            password = (data.get('password') or '').strip()

            if not email or not password:
                return jsonify({'ok': False, 'error': 'Email and password are required'}), 400

            user = User.query.filter_by(email=email).first()

            if not user or not user.check_password(password):
                return jsonify({'ok': False, 'error': 'Invalid credentials'}), 401

            token = generate_token(user.id)

            return jsonify({
                'ok': True,
                'token': token,
                'user': {
                    'id': user.id,
                    'email': user.email,
                    'display_name': user.display_name,
                    'created_at': user.created_at.isoformat()
                }
            })
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 500

    @app.route('/api/auth/register', methods=['POST'])
    def api_auth_register():
        """Register new user and get JWT token"""
        try:
            data = request.get_json(force=True, silent=True) or {}
            email = (data.get('email') or '').strip().lower()
            display_name = (data.get('display_name') or '').strip()
            password = (data.get('password') or '').strip()

            if not email or not display_name or not password:
                return jsonify({'ok': False, 'error': 'All fields are required'}), 400

            if User.query.filter_by(email=email).first():
                return jsonify({'ok': False, 'error': 'Email already registered'}), 400

            user = User(email=email, display_name=display_name)
            user.set_password(password)
            db.session.add(user)
            db.session.commit()

            token = generate_token(user.id)

            return jsonify({
                'ok': True,
                'token': token,
                'user': {
                    'id': user.id,
                    'email': user.email,
                    'display_name': user.display_name,
                    'created_at': user.created_at.isoformat()
                }
            })
        except Exception as e:
            db.session.rollback()
            return jsonify({'ok': False, 'error': str(e)}), 500

    @app.route('/api/auth/logout', methods=['POST'])
    @token_required
    def api_auth_logout():
        """Logout (client should delete token)"""
        return jsonify({'ok': True})

    # =========================
    # Search Endpoint
    # =========================

    @app.route('/api/search', methods=['POST'])
    @token_required
    def api_search():
        """Search for tracks"""
        try:
            data = request.get_json(force=True, silent=True) or {}
            query = (data.get('q') or '').strip()

            if not query:
                return jsonify({'ok': True, 'results': []})

            results = get_songs(query)
            return jsonify({'ok': True, 'results': results})
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 500

    # =========================
    # Playlist Endpoints
    # =========================

    @app.route('/api/playlist', methods=['GET'])
    @token_required
    def api_get_playlist():
        """Get user's playlist"""
        try:
            playlist = get_or_create_default_playlist(g.current_user.id)

            items = (
                db.session.query(PlaylistItem, Track)
                .join(Track, PlaylistItem.track_id == Track.id)
                .filter(PlaylistItem.playlist_id == playlist.id)
                .order_by(PlaylistItem.added_at.desc())
                .all()
            )

            items_data = []
            for item, track in items:
                items_data.append({
                    'id': item.id,
                    'playlist_id': item.playlist_id,
                    'track_id': item.track_id,
                    'added_at': item.added_at.isoformat(),
                    'track': {
                        'id': track.id,
                        'external_id': track.external_id,
                        'title': track.title,
                        'artist': track.artist,
                        'stream_url': track.stream_url,
                        'energy_level': track.energy_level,
                        'tempo': track.tempo,
                        'mood': track.mood
                    }
                })

            return jsonify({
                'ok': True,
                'items': items_data,
                'total': len(items_data)
            })
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 500

    # =========================
    # Messages Endpoints
    # =========================

    @app.route('/api/threads', methods=['GET'])
    @token_required
    def api_get_threads():
        """Get all message threads for user"""
        try:
            from sqlalchemy import or_

            threads = Thread.query.filter(
                or_(
                    Thread.user_a_id == g.current_user.id,
                    Thread.user_b_id == g.current_user.id
                )
            ).all()

            threads_data = []
            for t in threads:
                other_id = t.user_b_id if t.user_a_id == g.current_user.id else t.user_a_id
                other = db.session.get(User, other_id)

                last_msg = Message.query.filter_by(thread_id=t.id).order_by(
                    Message.created_at.desc()
                ).first()

                unread_count = Message.query.filter(
                    Message.thread_id == t.id,
                    Message.author_id != g.current_user.id,
                    Message.author_id.isnot(None),
                    Message.is_read == False
                ).count()

                threads_data.append({
                    'id': t.id,
                    'user_a_id': t.user_a_id,
                    'user_b_id': t.user_b_id,
                    'started_at': t.started_at.isoformat(),
                    'other_user_name': other.display_name if other else 'Unknown',
                    'unread_count': unread_count,
                    'last_message': {
                        'id': last_msg.id,
                        'body': last_msg.body,
                        'created_at': last_msg.created_at.isoformat(),
                        'author_id': last_msg.author_id
                    } if last_msg else None
                })

            return jsonify({'ok': True, 'threads': threads_data})
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 500

    @app.route('/api/send_message', methods=['POST'])
    @token_required
    def api_send_message():
        """Send a message in a thread"""
        try:
            data = request.get_json(force=True, silent=True) or {}
            thread_id = data.get('thread_id')
            body = (data.get('body') or '').strip()

            if not thread_id or not body:
                return jsonify({'ok': False, 'error': 'Missing thread_id or body'}), 400

            thread = db.session.get(Thread, thread_id)
            if not thread:
                return jsonify({'ok': False, 'error': 'Thread not found'}), 404

            if g.current_user.id not in (thread.user_a_id, thread.user_b_id):
                return jsonify({'ok': False, 'error': 'Access denied'}), 403

            msg = Message(
                thread_id=thread_id,
                author_id=g.current_user.id,
                body=body
            )
            db.session.add(msg)
            db.session.commit()

            return jsonify({
                'ok': True,
                'message': {
                    'id': msg.id,
                    'thread_id': msg.thread_id,
                    'author_id': msg.author_id,
                    'author_name': g.current_user.display_name,
                    'body': msg.body,
                    'created_at': msg.created_at.isoformat(),
                    'is_read': msg.is_read,
                    'is_mine': True
                }
            })
        except Exception as e:
            db.session.rollback()
            return jsonify({'ok': False, 'error': str(e)}), 500

    # =========================
    # Online Users Endpoint
    # =========================

    @app.route('/api/online_users', methods=['GET'])
    @token_required
    def api_online_users():
        """Get online users"""
        try:
            from datetime import timedelta

            online_threshold = datetime.utcnow() - timedelta(minutes=15)

            activities = (
                UserActivity.query
                .filter(UserActivity.last_seen >= online_threshold)
                .order_by(UserActivity.last_seen.desc())
                .limit(15)
                .all()
            )

            users_data = []
            for activity in activities:
                if activity.user_id == g.current_user.id:
                    continue

                user = db.session.get(User, activity.user_id)
                if not user:
                    continue

                track = None
                if activity.current_track_id:
                    track_obj = db.session.get(Track, activity.current_track_id)
                    if track_obj:
                        track = {
                            'id': track_obj.id,
                            'title': track_obj.title,
                            'artist': track_obj.artist
                        }

                time_diff = datetime.utcnow() - activity.last_seen
                if time_diff.total_seconds() < 60:
                    last_seen_text = "Just now"
                elif time_diff.total_seconds() < 3600:
                    minutes = int(time_diff.total_seconds() / 60)
                    last_seen_text = f"{minutes} min ago"
                else:
                    hours = int(time_diff.total_seconds() / 3600)
                    last_seen_text = f"{hours} hr ago"

                users_data.append({
                    'user': {
                        'id': user.id,
                        'display_name': user.display_name
                    },
                    'track': track,
                    'last_seen': last_seen_text,
                    'is_playing': activity.current_track_id is not None
                })

            return jsonify({'ok': True, 'users': users_data})
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 500

    # =========================
    # Random Tracks Endpoint
    # =========================

    @app.route('/api/random_tracks', methods=['GET'])
    @token_required
    def api_random_tracks():
        """Get random tracks for home screen"""
        try:
            count = request.args.get('count', 8, type=int)
            tracks = get_random_tracks(count)

            tracks_data = []
            for track in tracks:
                if isinstance(track, dict):
                    tracks_data.append(track)
                else:
                    tracks_data.append({
                        'id': track.id,
                        'external_id': track.external_id,
                        'title': track.title,
                        'artist': track.artist,
                        'stream_url': track.stream_url,
                        'energy_level': track.energy_level,
                        'tempo': track.tempo,
                        'mood': track.mood
                    })

            return jsonify({'ok': True, 'tracks': tracks_data})
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 500

    print("[Mobile API] Routes registered successfully")


# Instructions for integrating with app.py:
"""
Add to the top of app.py:
    from mobile_api import register_mobile_routes

Add after 'db = SQLAlchemy(app)':
    register_mobile_routes(app, db)

Or simply copy the routes above directly into app.py.

Also install required packages:
    pip install flask-cors pyjwt
"""
