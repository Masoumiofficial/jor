"""Field encryption (AES-256-GCM envelope) and HMAC blind indexes.

Design (PHASE1 §5.4):
- A KEK (from Secrets Manager/KMS via env) wraps a per-user DEK.
- Sensitive values are encrypted with the user DEK; deleting the wrapped
  DEK row destroys the user's ciphertext (crypto-shredding).
- Telegram ids are additionally indexed with HMAC-SHA256 + separate pepper
  so lookups never require scanning/decrypting every row.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def _b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode())


class FieldCipher:
    """AES-GCM with a random 32-byte data key."""

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("data key must be 32 bytes")
        self._key = key
        self._gcm = AESGCM(key)

    @classmethod
    def generate(cls) -> FieldCipher:
        return cls(os.urandom(32))

    @property
    def key_bytes(self) -> bytes:
        return self._key  # only used to wrap the DEK with the KEK

    def encrypt(self, plaintext: str) -> str:
        nonce = os.urandom(12)
        ct = self._gcm.encrypt(nonce, plaintext.encode(), None)
        return _b64e(nonce + ct)

    def decrypt(self, token: str) -> str:
        raw = _b64d(token)
        nonce, ct = raw[:12], raw[12:]
        return self._gcm.decrypt(nonce, ct, None).decode()

    def encrypt_bytes(self, data: bytes) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._gcm.encrypt(nonce, data, None)

    def decrypt_bytes(self, blob: bytes) -> bytes:
        return self._gcm.decrypt(blob[:12], blob[12:], None)


class KeyWrapper:
    """Wraps per-user data keys with the KEK."""

    def __init__(self, kek: bytes) -> None:
        if len(kek) != 32:
            raise ValueError("KEK must be 32 bytes")
        self._gcm = AESGCM(kek)

    def wrap(self, dek: bytes) -> str:
        nonce = os.urandom(12)
        return _b64e(nonce + self._gcm.encrypt(nonce, dek, None))

    def unwrap(self, wrapped: str) -> bytes:
        raw = _b64d(wrapped)
        return self._gcm.decrypt(raw[:12], raw[12:], None)


class BlindIndex:
    def __init__(self, pepper: bytes) -> None:
        self._pepper = pepper

    def index(self, value: str) -> str:
        return hmac.new(self._pepper, value.encode(), hashlib.sha256).hexdigest()
