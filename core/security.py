"""Password hashing (argon2), web-session JWTs and opaque API tokens (stored as sha256)."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

API_TOKEN_PREFIX = "twg_"  # noqa: S105 - not a secret
_JWT_ALG = "HS256"
_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def new_api_token() -> str:
    # token_urlsafe never contains '.', so API tokens can't be confused with JWTs.
    return API_TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def create_jwt(user_id: uuid.UUID, *, secret: str, now: datetime, ttl: timedelta) -> str:
    payload = {"sub": str(user_id), "iat": int(now.timestamp()), "exp": int((now + ttl).timestamp())}
    return jwt.encode(payload, secret, algorithm=_JWT_ALG)


def decode_jwt(token: str, *, secret: str, now: datetime) -> uuid.UUID | None:
    """Return the user id for a valid, unexpired JWT, else None. Expiry uses the injected clock."""
    try:
        payload = jwt.decode(token, secret, algorithms=[_JWT_ALG], options={"verify_exp": False})
        if int(payload["exp"]) <= int(now.timestamp()):
            return None
        return uuid.UUID(str(payload["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        return None
