"""Encrypting a connection's API key at rest (H13-6a), with Fernet from ``cryptography``.

The secret is ``LITERATE_KEY_SECRET`` in the environment, never in the database or the repository:
one Fernet key, or several separated by commas while it is being rotated (the first encrypts,
any of them decrypts; ``docs/DEPLOY.md``). No message here holds a key, a token or the secret.
"""

from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

SECRET_ENV = "LITERATE_KEY_SECRET"
NO_SECRET = (
    f"This server cannot keep API keys: its admin has not set {SECRET_ENV}. A connection to a"
    " model server that needs no key can still be saved."
)
BAD_SECRET = f"{SECRET_ENV} on this server is not a valid Fernet key: ask the server's admin."
UNREADABLE = (
    f"The key of the connection {{name!r}} cannot be read with this server's {SECRET_ENV} (it was"
    " changed or lost): enter the key again."
)


class KeySecretError(ValueError):
    """The secret is missing or wrong, or a stored key cannot be decrypted with it."""


def _fernet() -> MultiFernet:
    parts = [p.strip() for p in os.environ.get(SECRET_ENV, "").split(",") if p.strip()]
    if not parts:
        raise KeySecretError(NO_SECRET)
    try:
        return MultiFernet([Fernet(part) for part in parts])
    except (ValueError, TypeError):
        raise KeySecretError(BAD_SECRET) from None


def encrypt(key: str) -> str:
    """``key`` encrypted with the server's secret (a Fernet token).

    Raises:
        KeySecretError: no secret, or not a Fernet key.
    """
    return _fernet().encrypt(key.encode("utf-8")).decode("ascii")


def decrypt(token: str, name: str) -> str:
    """The key in ``token``; only a run building its runtime and the owner's connection check call
    this.

    Raises:
        KeySecretError: no secret, or it cannot decrypt ``token`` (connection ``name``).
    """
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise KeySecretError(UNREADABLE.format(name=name)) from None
