"""Symmetric encryption helper for secrets stored in the database
(e.g. the SMTP password). The key is derived from Flask SECRET_KEY via
SHA-256, so changing SECRET_KEY invalidates stored secrets - they must be
re-entered in that case.
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from flask import current_app


def _fernet() -> Fernet:
    digest = hashlib.sha256(current_app.config["SECRET_KEY"].encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plaintext: str) -> str:
    token = _fernet().encrypt(plaintext.encode("utf-8"))
    return token.decode("utf-8")


def decrypt_secret(ciphertext: str | None) -> str | None:
    if not ciphertext:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except (InvalidToken, Exception):
        return None
