"""Hand a secret from the API to a worker exactly once.

Used for the sign-in a user types so AI Video can record pages behind a login. It
must reach the worker, but must not be in the database, in a Celery message (those
are logged and redelivered) or readable in Redis (which production persists to
disk). So it sits in Redis encrypted, under the job's token, for at most `TTL_S`,
and reading it deletes it. The key comes from the token-signing secret, which the
API and workers already share.
"""

from __future__ import annotations

import base64
import hashlib
import json

import redis
from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

TTL_S = 15 * 60  # long enough to wait behind one long render


def _client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=2, socket_timeout=3)


def _box() -> Fernet:
    secret = get_settings().resolved_auth_secret().encode()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"revease-onetime|" + secret).digest()))


def put(token: str, data: dict[str, str]) -> None:
    """Raises redis.RedisError when the secret could not be handed over."""
    _client().setex(f"revease:onetime:{token}", TTL_S, _box().encrypt(json.dumps(data).encode()))


def take(token: str) -> dict[str, str] | None:
    """The secret, once. None when it expired, was already taken or can't be read."""
    raw = _client().getdel(f"revease:onetime:{token}")
    try:
        return json.loads(_box().decrypt(raw)) if raw else None
    except (InvalidToken, ValueError):
        return None


def drop(token: str | None) -> None:
    if token:
        try:
            _client().delete(f"revease:onetime:{token}")
        except redis.RedisError:
            pass  # it expires by itself
