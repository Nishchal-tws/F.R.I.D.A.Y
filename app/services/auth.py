"""Single-owner local authentication using Argon2id and revocable session tokens.

Account and session data live in ``user_data_dir() / "auth.db"`` — never inside
the workspace FRIDAY can edit.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, WebSocket
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.paths import user_data_dir

SESSION_TTL_DAYS = 90
MAX_FAILED_LOGINS = 5
RATE_LIMIT_WINDOW_SECONDS = 60


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class AuthService:
    """Manages the single local owner account and device sessions."""

    def __init__(self, db_path: Path | None = None):
        self._db_path = db_path
        self._hasher = PasswordHasher()  # Argon2id with OWASP-safe defaults
        self._failed_attempts: list[float] = []

    @property
    def db_path(self) -> Path:
        path = self._db_path or (user_data_dir() / "auth.db")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS owner_account (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                token_hash TEXT UNIQUE NOT NULL,
                device_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_used_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()
        return conn

    def is_setup_complete(self) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM owner_account WHERE id = 1").fetchone()
            return row is not None

    def _create_session(self, conn: sqlite3.Connection, device_name: str) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        now = _utc_now()
        expires = now + timedelta(days=SESSION_TTL_DAYS)
        conn.execute(
            """
            INSERT INTO sessions (id, token_hash, device_name, created_at, last_used_at, expires_at, revoked)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (
                uuid.uuid4().hex,
                _hash_token(token),
                (device_name or "desktop").strip()[:64] or "desktop",
                now.isoformat(),
                now.isoformat(),
                expires.isoformat(),
            ),
        )
        conn.commit()
        return token, expires.isoformat()

    def signup(self, email: str, password: str, device_name: str = "desktop") -> dict:
        clean_email = (email or "").strip().lower()
        if "@" not in clean_email or "." not in clean_email.split("@", 1)[-1]:
            raise AuthError("Please provide a valid email address.", status_code=400)
        if not password or len(password) < 8:
            raise AuthError("Password must be at least 8 characters long.", status_code=400)

        with self._connect() as conn:
            existing = conn.execute("SELECT 1 FROM owner_account WHERE id = 1").fetchone()
            if existing is not None:
                raise AuthError("Owner account already exists. Sign in instead.", status_code=409)

            pw_hash = self._hasher.hash(password)
            conn.execute(
                "INSERT INTO owner_account (id, email, password_hash, created_at) VALUES (1, ?, ?, ?)",
                (clean_email, pw_hash, _utc_now().isoformat()),
            )
            token, expires_at = self._create_session(conn, device_name)

        return {"token": token, "email": clean_email, "expires_at": expires_at}

    def _check_rate_limit(self) -> None:
        now = time.monotonic()
        self._failed_attempts = [t for t in self._failed_attempts if now - t < RATE_LIMIT_WINDOW_SECONDS]
        if len(self._failed_attempts) >= MAX_FAILED_LOGINS:
            raise AuthError("Too many failed login attempts. Try again shortly.", status_code=429)

    def login(self, email: str, password: str, device_name: str = "desktop") -> dict:
        self._check_rate_limit()
        clean_email = (email or "").strip().lower()

        with self._connect() as conn:
            row = conn.execute("SELECT email, password_hash FROM owner_account WHERE id = 1").fetchone()
            if row is None or row["email"] != clean_email:
                self._failed_attempts.append(time.monotonic())
                raise AuthError("Invalid email or password.", status_code=401)
            try:
                self._hasher.verify(row["password_hash"], password or "")
            except VerifyMismatchError:
                self._failed_attempts.append(time.monotonic())
                raise AuthError("Invalid email or password.", status_code=401)

            if self._hasher.check_needs_rehash(row["password_hash"]):
                conn.execute(
                    "UPDATE owner_account SET password_hash = ? WHERE id = 1",
                    (self._hasher.hash(password),),
                )

            self._failed_attempts.clear()
            token, expires_at = self._create_session(conn, device_name)

        return {"token": token, "email": row["email"], "expires_at": expires_at}

    def verify_token(self, token: str) -> dict | None:
        if not token:
            return None
        token_hash = _hash_token(token)
        now = _utc_now()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT s.id, s.device_name, s.expires_at, s.revoked, o.email
                FROM sessions s
                JOIN owner_account o ON o.id = 1
                WHERE s.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()
            if row is None or row["revoked"]:
                return None
            expires = datetime.fromisoformat(row["expires_at"])
            if expires <= now:
                return None
            new_expires = (now + timedelta(days=SESSION_TTL_DAYS)).isoformat()
            conn.execute(
                "UPDATE sessions SET last_used_at = ?, expires_at = ? WHERE id = ?",
                (now.isoformat(), new_expires, row["id"]),
            )
            conn.commit()
            return {
                "session_id": row["id"],
                "email": row["email"],
                "device_name": row["device_name"],
                "expires_at": new_expires,
            }

    def logout(self, token: str) -> bool:
        if not token:
            return False
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE sessions SET revoked = 1 WHERE token_hash = ? AND revoked = 0",
                (_hash_token(token),),
            )
            conn.commit()
            return cur.rowcount > 0

    def logout_all(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("UPDATE sessions SET revoked = 1 WHERE revoked = 0")
            conn.commit()
            return cur.rowcount

    def reset_password(self, new_password: str) -> None:
        if not new_password or len(new_password) < 8:
            raise AuthError("Password must be at least 8 characters long.", status_code=400)
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM owner_account WHERE id = 1").fetchone()
            if row is None:
                raise AuthError("No owner account exists yet.", status_code=404)
            conn.execute(
                "UPDATE owner_account SET password_hash = ? WHERE id = 1",
                (self._hasher.hash(new_password),),
            )
            conn.execute("UPDATE sessions SET revoked = 1 WHERE revoked = 0")
            conn.commit()


_auth_service = AuthService()


def get_auth_service() -> AuthService:
    return _auth_service


def _extract_bearer(header_value: str | None) -> str | None:
    if not header_value:
        return None
    parts = header_value.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None


_bearer_scheme = HTTPBearer(auto_error=False)


def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> dict:
    """FastAPI dependency: require a valid session Bearer token."""
    token = credentials.credentials if credentials is not None else ""
    session = get_auth_service().verify_token(token)
    if session is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return session


def authenticate_websocket(websocket: WebSocket) -> dict | None:
    """Validate a WebSocket connection via Authorization header or ?token= query param."""
    token = _extract_bearer(websocket.headers.get("authorization")) or websocket.query_params.get("token")
    return get_auth_service().verify_token(token or "")
