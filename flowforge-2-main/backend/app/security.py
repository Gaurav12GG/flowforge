"""Passwords (scrypt), signed tokens (HMAC), credential encryption (Fernet), rate limiting."""
import base64
import hashlib
import hmac
import json
import os
import threading
import time
from cryptography.fernet import Fernet, InvalidToken
from . import config

_KEY = hashlib.sha256(("jwt:" + config.SECRET).encode()).digest()
_FERNET = Fernet(base64.urlsafe_b64encode(hashlib.sha256(("cred:" + config.SECRET).encode()).digest()))


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"s1${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(user_id: str, days: int = 14) -> str:
    body = _b64(json.dumps({"u": user_id, "exp": int(time.time() + days * 86400)}).encode())
    sig = _b64(hmac.new(_KEY, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str):
    try:
        body, sig = token.split(".")
        good = _b64(hmac.new(_KEY, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        data = json.loads(_unb64(body))
        return data["u"] if data["exp"] > time.time() else None
    except Exception:
        return None


def encrypt(obj) -> str:
    return _FERNET.encrypt(json.dumps(obj).encode()).decode()


def decrypt(s: str):
    try:
        return json.loads(_FERNET.decrypt(s.encode()))
    except InvalidToken:
        raise ValueError("Cannot decrypt credential (FLOWFORGE_SECRET changed since it was saved). Open Credentials, click Edit, re-enter the key and Save.")


class RateLimiter:
    def __init__(self, limit, per):
        self.limit, self.per, self.hits, self.lock = limit, per, {}, threading.Lock()

    def allow(self, key) -> bool:
        now = time.time()
        with self.lock:
            hits = [t for t in self.hits.get(key, []) if now - t < self.per]
            ok = len(hits) < self.limit
            if ok:
                hits.append(now)
            self.hits[key] = hits
            if len(self.hits) > 5000:
                self.hits = {k: v for k, v in self.hits.items() if v and now - v[-1] < self.per}
            return ok
