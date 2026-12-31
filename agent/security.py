"""Admin password hashing, session management, and config persistence (stdlib only)."""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

PBKDF2_ITERATIONS = 180_000
SESSION_TTL = 1800  # 30 minutes

_sessions_lock = threading.Lock()
_sessions = {}  # token -> expire_ts


def hash_password(password: str, salt_hex: str = None) -> dict:
    if not salt_hex:
        salt_hex = secrets.token_hex(16)
    salt = bytes.fromhex(salt_hex)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return {
        "algo": "pbkdf2_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": salt_hex,
        "hash": dk.hex(),
    }


def verify_password(password: str, record: dict) -> bool:
    if not password or not isinstance(record, dict):
        return False
    salt_hex = record.get("salt")
    expected_hex = record.get("hash")
    iterations = int(record.get("iterations", PBKDF2_ITERATIONS))
    if not salt_hex or not expected_hex:
        return False
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(dk.hex(), expected_hex)


def create_session() -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _sessions_lock:
        # Prune expired tokens
        expired = [k for k, exp in _sessions.items() if exp < now]
        for k in expired:
            _sessions.pop(k, None)
        _sessions[token] = now + SESSION_TTL
    return token


def check_session(token: str) -> bool:
    if not token:
        return False
    now = time.time()
    with _sessions_lock:
        exp = _sessions.get(token)
        if not exp or exp < now:
            _sessions.pop(token, None)
            return False
        _sessions[token] = now + SESSION_TTL  # sliding expiration
        return True


def revoke_session(token: str):
    if not token:
        return
    with _sessions_lock:
        _sessions.pop(token, None)


def default_config(hostname: str = "mac") -> dict:
    return {
        "admin_password": None,
        "paused": False,
        "game_limit": {
            "enabled": False,
            "limit_minutes": 60,
        },
        "sync": {
            "enabled": False,
            "endpoint_url": "",
            "token": "",
            "device_id": hostname.lower().replace(" ", "-")[:40] or "device-1",
            "device_name": hostname or "默认设备",
            "interval_minutes": 15,
            "daily_sync_time": "23:55",
            "last_sync_ts": None,
            "last_sync_status": "",
            "last_sync_error": "",
        },
    }


def load_config(path: str, hostname: str = "mac") -> dict:
    cfg = default_config(hostname)
    if not os.path.exists(path):
        return cfg
    try:
        raw = json.load(open(path, encoding="utf-8"))
        if isinstance(raw, dict):
            cfg["admin_password"] = raw.get("admin_password")
            cfg["paused"] = bool(raw.get("paused", False))
            if isinstance(raw.get("game_limit"), dict):
                cfg["game_limit"].update(raw["game_limit"])
            if isinstance(raw.get("sync"), dict):
                cfg["sync"].update(raw["sync"])
    except Exception:
        pass
    return cfg


def save_config(path: str, cfg: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
