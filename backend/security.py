"""Passwords (scrypt), sessions (random token in an HttpOnly cookie) and roles."""
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request

from .database import db

COOKIE = "stockcontrol_session"
SESSION_HOURS = 12
MAX_FAILURES, LOCK_SECONDS = 5, 60
_failures: dict = {}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${key.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, key = stored.split("$")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(actual.hex(), key)


_DUMMY = hash_password("no such user")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(username: str, password: str) -> str:
    username = username.strip().lower()
    recent = [t for t in _failures.get(username, []) if time.time() - t < LOCK_SECONDS]
    if len(recent) >= MAX_FAILURES:
        raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
    with db.tx() as c:
        user = c.one("SELECT * FROM users WHERE username = ? AND active = 1", (username,))
        ok = check_password(password, user["password_hash"] if user else _DUMMY)
        if user and ok:
            _failures.pop(username, None)
            token, now = secrets.token_urlsafe(32), datetime.now()
            c.run("DELETE FROM sessions WHERE expires_at < ?", (str(now)[:19],))
            c.run("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?,?,?)",
                  (_digest(token), user["id"], str(now + timedelta(hours=SESSION_HOURS))[:19]))
            return token
    _failures[username] = recent + [time.time()]
    raise HTTPException(401, "Wrong username or password.")


def logout(request: Request):
    with db.tx() as c:
        c.run("DELETE FROM sessions WHERE token_hash = ?", (_digest(request.cookies.get(COOKIE, "")),))


def current_user(request: Request) -> dict:
    with db.tx() as c:
        user = c.one(
            "SELECT u.id, u.username, u.full_name, u.role FROM sessions s "
            "JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1",
            (_digest(request.cookies.get(COOKIE, "")), str(datetime.now())[:19]))
    if not user:
        raise HTTPException(401, "Sign in to continue.")
    return user


def manager(user: dict = Depends(current_user)) -> dict:
    if user["role"] not in ("admin", "manager"):
        raise HTTPException(403, "This action needs the manager role.")
    return user


def admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "This action needs the administrator role.")
    return user
