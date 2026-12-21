"""Authentication, roles and workspace isolation.

- Passwords are hashed with scrypt (Python standard library) and a random salt per user.
- Login returns a signed JWT (HS256) that expires after JWT_EXPIRE_MINUTES.
- Every data endpoint depends on `require_role(...)`, which checks on the server that the
  caller is signed in AND is a member of the workspace named in the X-Workspace-Id header
  with at least the required role. Queries then filter on that workspace id, so one
  workspace can never read another workspace's documents.

Roles: viewer (read and ask) < editor (upload, delete, reports) < owner (manage members).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt
from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings
from app.db import connection

log = logging.getLogger("docintel.auth")

ROLE_LEVEL = {"viewer": 1, "editor": 2, "owner": 3}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_bearer = HTTPBearer(auto_error=False)


# --------------------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _scheme, salt_b64, digest_b64 = stored.split("$")
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(digest_b64)
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return hmac.compare_digest(digest, expected)


# --------------------------------------------------------------------------- tokens

@lru_cache
def _secret() -> str:
    secret = get_settings().jwt_secret
    if not secret:
        log.warning("JWT_SECRET is not set; using a random secret (sessions end on restart).")
        secret = secrets.token_urlsafe(48)
    return secret


def create_token(user_id: str) -> str:
    now = datetime.now(UTC)
    payload = {"sub": user_id, "iat": now, "exp": now + timedelta(minutes=get_settings().jwt_expire_minutes)}
    return jwt.encode(payload, _secret(), algorithm="HS256")


def _decode(token: str) -> str:
    try:
        return jwt.decode(token, _secret(), algorithms=["HS256"])["sub"]
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Your session has expired. Please sign in again.") from None
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Invalid session. Please sign in again.") from None


# --------------------------------------------------------------------------- users

def create_user(email: str, name: str, password: str) -> dict:
    """Create a user and a personal workspace in which they are the owner."""
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Enter a valid email address.")
    if len(password) < 8:
        raise HTTPException(422, "Use a password of at least 8 characters.")
    user_id, workspace_id = str(uuid.uuid4()), str(uuid.uuid4())
    with connection() as conn, conn.transaction():
        if conn.execute("SELECT 1 FROM users WHERE email = %s", (email,)).fetchone():
            raise HTTPException(409, "An account with this email already exists.")
        conn.execute(
            "INSERT INTO users (id, email, name, password_hash) VALUES (%s,%s,%s,%s)",
            (user_id, email, name.strip() or email, hash_password(password)),
        )
        conn.execute("INSERT INTO workspaces (id, name) VALUES (%s,%s)", (workspace_id, f"{name.strip() or email}'s workspace"))
        conn.execute(
            "INSERT INTO memberships (user_id, workspace_id, role) VALUES (%s,%s,'owner')",
            (user_id, workspace_id),
        )
    return {"id": user_id, "email": email, "name": name, "workspace_id": workspace_id}


def authenticate(email: str, password: str) -> dict:
    with connection() as conn:
        user = conn.execute(
            "SELECT id, email, name, password_hash FROM users WHERE email = %s", (email.strip().lower(),)
        ).fetchone()
    # Same message for unknown email and wrong password, so accounts can't be discovered.
    if user is None or not verify_password(password, user["password_hash"]):
        raise HTTPException(401, "Email or password is incorrect.")
    return {"id": str(user["id"]), "email": user["email"], "name": user["name"]}


def workspaces_for(user_id: str) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT w.id, w.name, m.role FROM memberships m JOIN workspaces w ON w.id = m.workspace_id "
            "WHERE m.user_id = %s ORDER BY w.created_at",
            (user_id,),
        ).fetchall()
    return [{"id": str(r["id"]), "name": r["name"], "role": r["role"]} for r in rows]


# --------------------------------------------------------------------------- dependencies

@dataclass(frozen=True)
class Context:
    """Who is calling and in which workspace. Passed to every data function."""

    user_id: str
    email: str
    workspace_id: str
    role: str


def current_user(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict:
    if credentials is None:
        raise HTTPException(401, "Please sign in.")
    user_id = _decode(credentials.credentials)
    with connection() as conn:
        user = conn.execute("SELECT id, email, name FROM users WHERE id = %s", (user_id,)).fetchone()
    if user is None:
        raise HTTPException(401, "This account no longer exists.")
    return {"id": str(user["id"]), "email": user["email"], "name": user["name"]}


def require_role(minimum: str):
    """FastAPI dependency: caller must belong to the requested workspace with this role or higher."""

    def dependency(
        user: dict = Depends(current_user),
        x_workspace_id: str | None = Header(None, alias="X-Workspace-Id"),
    ) -> Context:
        if not x_workspace_id:
            raise HTTPException(400, "Choose a workspace (X-Workspace-Id header is missing).")
        try:
            uuid.UUID(x_workspace_id)
        except ValueError:
            raise HTTPException(400, "Invalid workspace id.") from None
        with connection() as conn:
            row = conn.execute(
                "SELECT role FROM memberships WHERE user_id = %s AND workspace_id = %s",
                (user["id"], x_workspace_id),
            ).fetchone()
        # Not a member: answer 404 so the existence of other workspaces is not revealed.
        if row is None:
            raise HTTPException(404, "Workspace not found.")
        if ROLE_LEVEL[row["role"]] < ROLE_LEVEL[minimum]:
            raise HTTPException(403, f"Your role ({row['role']}) cannot do this. {minimum.capitalize()} access is required.")
        return Context(user["id"], user["email"], x_workspace_id, row["role"])

    return dependency
