"""
BoBClaw Gateway — Database Layer

SQLite  : refresh_tokens, rate_limits (local gateway state)
Postgres: proxied queries to conversations/messages (shared pool with core)
"""
import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import aiosqlite
import asyncpg

from config import config

logger = logging.getLogger(__name__)

# SQLite database path. Defaults relative to CWD (bobclaw-gateway/) but can be
# redirected by tests/CI so SQLite sidecars do not land in the repo tree.
_SQLITE_PATH = os.environ.get("GATEWAY_SQLITE_PATH", "gateway.db")
_SQLITE_JOURNAL_MODES = {"DELETE", "TRUNCATE", "PERSIST", "MEMORY", "WAL", "OFF"}

# Module-level Postgres pool (lazy-initialized, cached)
_postgres_pool: Optional[asyncpg.Pool] = None


# ---------------------------------------------------------------------------
# SQLite — setup & refresh tokens
# ---------------------------------------------------------------------------


def _sqlite_path() -> str:
    return os.environ.get("GATEWAY_SQLITE_PATH", _SQLITE_PATH)


@asynccontextmanager
async def _sqlite_connection():
    sqlite_path = _sqlite_path()
    parent = Path(sqlite_path).expanduser().parent
    if str(parent) not in ("", "."):
        parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(sqlite_path) as db:
        journal_mode = os.environ.get("GATEWAY_SQLITE_JOURNAL_MODE", "").upper()
        if journal_mode:
            if journal_mode not in _SQLITE_JOURNAL_MODES:
                raise ValueError(f"Unsupported GATEWAY_SQLITE_JOURNAL_MODE={journal_mode!r}")
            await db.execute(f"PRAGMA journal_mode={journal_mode}")
        yield db


async def init_db() -> None:
    """Create SQLite tables if they do not already exist."""
    sqlite_path = _sqlite_path()
    async with _sqlite_connection() as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS refresh_tokens (
                token       TEXT PRIMARY KEY,
                user_id     TEXT NOT NULL,
                expires_at  TEXT NOT NULL,
                created_at  TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS rate_limits (
                key          TEXT PRIMARY KEY,
                count        INTEGER NOT NULL DEFAULT 0,
                window_start TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS totp_timesteps (
                user_id        TEXT PRIMARY KEY,
                last_timestep  INTEGER NOT NULL
            )
            """
        )
        await db.commit()
    logger.info("SQLite database initialised at %s", sqlite_path)
    from owner_sessions import initialize
    await initialize()
    from credential_auth import initialize as initialize_credentials
    await initialize_credentials()


async def create_refresh_token(user_id: Optional[str] = None) -> str:
    """Persist and return a new cryptographically-random refresh token."""
    from core import credential_state
    if user_id is None:
        user_id = os.environ['BOB_DEFAULT_OWNER'] if credential_state.enabled() else 'admin'
    token = secrets.token_urlsafe(48)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=config.REFRESH_TOKEN_DAYS)

    from core import credential_state
    credential_state.require_loaded()
    epoch = credential_state.loaded_epoch() if credential_state.enabled() else None
    async with _sqlite_connection() as db:
        await db.execute(
            "INSERT INTO refresh_tokens (token, user_id, expires_at, created_at, credential_epoch)"
            " VALUES (?, ?, ?, ?, ?)",
            (token, user_id, expires_at.isoformat(), now.isoformat(), epoch),
        )
        await db.commit()

    return token


async def validate_and_rotate_refresh_token(old_token: str) -> Optional[str]:
    """
    Validate *old_token*.  If valid and unexpired, delete it (rotation) and
    return a brand-new token.  Returns None if invalid or expired.
    """
    now = datetime.now(timezone.utc)

    from core import credential_state
    credential_state.require_loaded()
    epoch = credential_state.loaded_epoch() if credential_state.enabled() else None
    async with _sqlite_connection() as db:
        await db.execute('BEGIN IMMEDIATE')
        async with db.execute(
            "SELECT user_id, expires_at, credential_epoch FROM refresh_tokens WHERE token = ?",
            (old_token,),
        ) as cursor:
            row = await cursor.fetchone()

        if row is None:
            return None

        user_id, expires_at_str, stored_epoch = row
        if epoch is not None and (stored_epoch != epoch or user_id != os.environ['BOB_DEFAULT_OWNER']):
            return None
        expires_at = datetime.fromisoformat(expires_at_str)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if now > expires_at:
            await db.execute(
                "DELETE FROM refresh_tokens WHERE token = ?", (old_token,)
            )
            await db.commit()
            return None

        # Rotate: delete old, insert new
        await db.execute(
            "DELETE FROM refresh_tokens WHERE token = ?", (old_token,)
        )

        new_token = secrets.token_urlsafe(48)
        new_expires = now + timedelta(days=config.REFRESH_TOKEN_DAYS)
        await db.execute(
            "INSERT INTO refresh_tokens (token, user_id, expires_at, created_at, credential_epoch)"
            " VALUES (?, ?, ?, ?, ?)",
            (new_token, user_id, new_expires.isoformat(), now.isoformat(), epoch),
        )
        await db.commit()

    return new_token


async def invalidate_refresh_token(token: str) -> Optional[str]:
    """Remove a refresh token and identify the account signing out."""
    async with _sqlite_connection() as db:
        async with db.execute(
            "DELETE FROM refresh_tokens WHERE token = ? RETURNING user_id", (token,)
        ) as cursor:
            row = await cursor.fetchone()
        await db.commit()
        return row[0] if row else None


# ── TOTP replay protection ───────────────────────────────────────────


async def check_totp_replay(user_id: str, timestep: int) -> bool:
    """Return True if *timestep* is a replay (<= last accepted for *user_id*).

    Uses the shared SQLite sidecar so the replay persists across gateway
    restarts.  Returns False on the first login for a user.
    """
    async with _sqlite_connection() as db:
        async with db.execute(
            "SELECT last_timestep FROM totp_timesteps WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()
    if row is None:
        return False
    return timestep <= row[0]


async def store_totp_timestep(user_id: str, timestep: int) -> None:
    """Persist the last accepted TOTP timestep for *user_id*."""
    async with _sqlite_connection() as db:
        await db.execute(
            "INSERT INTO totp_timesteps (user_id, last_timestep) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET last_timestep = excluded.last_timestep",
            (user_id, timestep),
        )
        await db.commit()


# ---------------------------------------------------------------------------
# Postgres — shared pool with core
# ---------------------------------------------------------------------------


async def get_postgres_pool() -> asyncpg.Pool:
    """
    Lazily initialise and return the asyncpg connection pool.
    Uses min_size=0 so the pool starts without establishing any connections,
    which allows the gateway to start even when Postgres is temporarily down.
    """
    global _postgres_pool
    if _postgres_pool is None:
        _postgres_pool = await asyncpg.create_pool(
            config.POSTGRES_URL,
            min_size=0,
            max_size=10,
        )
    return _postgres_pool


async def close_postgres_pool() -> None:
    """Close the asyncpg pool if it is open."""
    global _postgres_pool
    if _postgres_pool is not None:
        await _postgres_pool.close()
        _postgres_pool = None
        logger.info("Postgres pool closed")
