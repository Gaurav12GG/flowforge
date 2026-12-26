"""Shared FastAPI helpers: auth dependency, error type, rate limiters."""
from fastapi import Header, HTTPException

from .. import db, security

LOGIN_LIMIT = security.RateLimiter(10, 300)
HOOK_LIMIT = security.RateLimiter(300, 60)


def err(status, msg):
    return HTTPException(status_code=status, detail=msg)


def current_user(authorization: str = Header(default="")):
    uid = security.read_token(authorization[7:]) if authorization.startswith("Bearer ") else None
    user = db.q1("SELECT id, email FROM users WHERE id=%s", (uid,)) if uid else None
    if not user:
        raise err(401, "Please sign in")
    return user


def client_ip(request):
    fwd = request.headers.get("x-forwarded-for")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?"))
