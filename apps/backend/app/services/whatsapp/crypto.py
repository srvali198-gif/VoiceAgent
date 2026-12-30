"""
Encryption for per-organization WhatsApp business access tokens.

Tokens from Embedded Signup are long-lived business integration tokens. They are stored
encrypted (Fernet, AES-128-CBC + HMAC) in whatsapp_integrations.config_metadata["access_token_enc"]
and never returned by the API.
"""

import base64
import hashlib
import logging
from typing import Any, Dict, Optional

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings

logger = logging.getLogger("edu_voice_backend.whatsapp.crypto")


class TokenEncryptionError(RuntimeError):
    pass


def _fernet() -> Fernet:
    key = (settings.WHATSAPP_TOKEN_ENCRYPTION_KEY or "").strip()
    if not key:
        raise TokenEncryptionError("WHATSAPP_TOKEN_ENCRYPTION_KEY is not configured")
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        # Accept any passphrase by deriving a valid 32-byte urlsafe key from it.
        derived = base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest())
        return Fernet(derived)


def encrypt_token(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()


def decrypt_token(token_enc: str) -> str:
    try:
        return _fernet().decrypt(token_enc.encode()).decode()
    except InvalidToken as exc:
        raise TokenEncryptionError("Stored WhatsApp token cannot be decrypted with the current key") from exc


def get_integration_token(config_metadata: Optional[Dict[str, Any]]) -> str:
    """Returns the plaintext token for an integration: encrypted value first, legacy plaintext second."""
    meta = config_metadata or {}
    enc = meta.get("access_token_enc")
    if enc:
        try:
            return decrypt_token(enc)
        except TokenEncryptionError as exc:
            logger.error("WhatsApp token decrypt failed: %s", exc)
            return ""
    return meta.get("access_token") or ""


def redact_metadata(config_metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Copy of config_metadata that is safe to return to the browser."""
    meta = dict(config_metadata or {})
    for k in ("access_token", "access_token_enc"):
        if k in meta:
            meta[k] = "***"
    return meta
