"""Password hashing (stdlib PBKDF2), JWT sessions, workspace embed-key & origin guards."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

import jwt
from fastapi import Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import AdminUser, Workspace
from app.db.session import get_db

_PBKDF2_ITERATIONS = 310_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), _PBKDF2_ITERATIONS
    ).hex()
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iters_str, salt, expected = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        computed = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters_str)
        ).hex()
        return hmac.compare_digest(computed, expected)
    except Exception:
        return False


def generate_embed_key() -> str:
    return f"kb_pub_{secrets.token_urlsafe(24)}"


def create_access_token(user: AdminUser) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=settings.jwt_expire_hours)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token",
        ) from exc


def get_admin_from_token(token: str, db: Session) -> Optional[AdminUser]:
    payload = decode_access_token(token)
    try:
        admin_id = int(payload.get("sub", ""))
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed authentication token",
        ) from exc
    return db.get(AdminUser, admin_id)


def get_current_admin(
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> AdminUser:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer token",
        )
    token = authorization.split(" ", 1)[1].strip()
    user = get_admin_from_token(token, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin user not found",
        )
    return user


def _normalize_origin(raw: str) -> str:
    parsed = urlparse(raw.strip())
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return raw.strip().rstrip("/").lower()


def enforce_allowed_origin(ws: Workspace, request: Request) -> None:
    """Enforce workspace allowed_origins_json on cross-origin browser requests."""
    allowed = [o.strip() for o in (ws.allowed_origins_json or []) if o and o.strip()]
    if not allowed or "*" in allowed:
        return

    origin = request.headers.get("origin")
    if not origin:
        return  # Non-browser or same-origin navigation without Origin header

    norm_origin = _normalize_origin(origin)
    # Always allow same-origin requests to KA Bot's own host
    req_host = request.headers.get("host", "").lower()
    if req_host and urlparse(norm_origin).netloc.lower() == req_host:
        return

    allowed_norm = {_normalize_origin(o) for o in allowed}
    if norm_origin not in allowed_norm:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin is not allowed for this workspace",
        )


def resolve_public_workspace(
    request: Request,
    bot_key: Optional[str] = Query(default=None),
    workspace_slug: Optional[str] = Query(default=None),
    x_bot_key: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> Workspace:
    """Resolve workspace for employee chat/widget.

    Non-default workspaces strictly require their scoped embed_key (bot_key / X-Bot-Key)
    so separate workspaces stay isolated.
    """
    key = (x_bot_key or bot_key or "").strip()
    if key:
        ws = db.query(Workspace).filter(Workspace.embed_key == key).first()
        if not ws:
            raise HTTPException(status_code=404, detail="Invalid bot embed key")
        enforce_allowed_origin(ws, request)
        return ws

    # Unauthenticated slug lookup is ONLY permitted for the single default workspace
    if workspace_slug and workspace_slug.strip() != settings.default_workspace_slug:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid bot_key is required to access non-default workspaces",
        )

    ws = (
        db.query(Workspace)
        .filter(Workspace.slug == settings.default_workspace_slug)
        .first()
    )
    if not ws:
        raise HTTPException(status_code=404, detail="No default workspace configured")
    enforce_allowed_origin(ws, request)
    return ws
