"""Request authentication for the brain API (plan §8).

The Next.js proxy is the only caller: it forwards the shared service token in
``x-brain-token`` and the logged-in Supabase auth user id in ``x-user-id``.
Upload, delete and run endpoints additionally require the employee's
``is_admin`` flag — no other permission model exists.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request

from brain.config import get_settings
from brain.db import get_pool, question_connections

EMPLOYEE_LOOKUP_SQL = """
SELECT e.id::text, e.is_admin
FROM public.employee_identities AS ei
JOIN public.employees AS e ON e.id = ei.employee_id
WHERE ei.auth_user_id = %s AND e.disabled_at IS NULL
LIMIT 1
"""


@dataclass(frozen=True)
class User:
    """The logged-in employee behind a proxied request."""

    auth_user_id: str
    employee_id: str
    is_admin: bool


def _token_ok(candidate: str, expected: str) -> bool:
    """Compare in constant time; encoded, because ``compare_digest`` raises on
    non-ASCII text and a bad key must be a 401, not a 500 (#2086)."""
    return hmac.compare_digest(candidate.encode(), expected.encode())


def _check_token(x_brain_token: str) -> None:
    """Reject a caller that does not hold the shared token."""
    expected = get_settings().brain_shared_token
    if expected is None:
        raise HTTPException(status_code=503, detail="BRAIN_SHARED_TOKEN is not set")
    if not _token_ok(x_brain_token, expected):
        raise HTTPException(status_code=401, detail="invalid x-brain-token")


def current_user(
    x_brain_token: str = Header(default=""),
    x_user_id: str = Header(default=""),
) -> User:
    """Authenticate the shared token and resolve the proxied employee."""
    _check_token(x_brain_token)
    try:
        auth_user_id = str(UUID(x_user_id))
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=401, detail="invalid x-user-id") from exc
    with question_connections(), get_pool().connection() as conn:
        row = conn.execute(EMPLOYEE_LOOKUP_SQL, (auth_user_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=403, detail="no active employee for x-user-id")
    employee_id, is_admin = row
    return User(
        auth_user_id=auth_user_id,
        employee_id=employee_id,
        is_admin=bool(is_admin),
    )


def require_log_reader(request: Request) -> None:
    """The dedicated log-reader credential: it opens the log routes and nothing else."""
    verifier = get_settings().brain_intake_log_reader_sha256 or ""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if (
        not re.fullmatch(r"[a-f0-9]{64}", verifier)
        or scheme != "Bearer"
        or not re.fullmatch(r"[a-zA-Z0-9]{48}", token)
        or not hmac.compare_digest(hashlib.sha256(token.encode("ascii")).hexdigest(), verifier)
    ):
        raise HTTPException(
            status_code=401, detail="Unauthorized", headers={"Cache-Control": "no-store"}
        )


def require_admin(user: Annotated[User, Depends(current_user)]) -> User:
    """Reject non-admin callers of upload, delete and run endpoints."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="admin required")
    return user


def require_service(
    x_brain_token: str = Header(default=""),
    x_user_id: str = Header(default=""),
) -> None:
    """Accept a server-to-server call carrying only the shared token.

    Used by the Teams bot route, which acts for no logged-in employee. The web
    proxy attaches the same token to every employee's request, so the token
    alone does not prove a service call: a request that also carries a
    signed-in person's id is refused (#2079).
    """
    _check_token(x_brain_token)
    if x_user_id:
        raise HTTPException(status_code=403, detail="service-only endpoint")


def admin_or_service(
    x_brain_token: str = Header(default=""),
    x_user_id: str = Header(default=""),
) -> User | None:
    """An admin employee, or ``None`` for a service call with no user header."""
    if not x_user_id:
        _check_token(x_brain_token)
        return None
    user = current_user(x_brain_token=x_brain_token, x_user_id=x_user_id)
    return require_admin(user)


def employee_or_service(
    x_brain_token: str = Header(default=""),
    x_user_id: str = Header(default=""),
) -> User | None:
    """An active employee, or ``None`` for a service call with no user header."""
    if not x_user_id:
        _check_token(x_brain_token)
        return None
    return current_user(x_brain_token=x_brain_token, x_user_id=x_user_id)


def _interviews_enabled() -> bool:
    """The tick's own send condition: env flag and admin-page switch both on."""
    # Imported lazily: brain.interview.tick pulls in the api package, so a
    # module-level import here would be circular.
    from brain.interview.tick import interviews_enabled

    with get_pool().connection() as conn:
        return interviews_enabled(conn, get_settings())


def admin_or_enabled_service(
    x_brain_token: str = Header(default=""),
    x_user_id: str = Header(default=""),
) -> User | None:
    """Gate for the endpoints behind the proactive Teams send (#591).

    The proactive channel used to answer to the shared token alone. Now an
    ``x-user-id`` caller must be an admin — the sanctioned nudge/invite
    pattern carries the brain token plus an admin user context — and a
    token-only service call is accepted only while the interview feature is
    enabled, the very condition the interview tick sends under, so the tick
    keeps working while the free-form channel stays closed otherwise.
    """
    if not x_user_id:
        _check_token(x_brain_token)
        if not _interviews_enabled():
            raise HTTPException(status_code=403, detail="interviews are disabled")
        return None
    return require_admin(current_user(x_brain_token=x_brain_token, x_user_id=x_user_id))


def require_colab_worker(authorization: str = Header(default="")) -> None:
    """Authenticate an ephemeral Google Colab worker via ``BRAIN_COLAB_WORKER_TOKEN`` (#664).

    Enforces master switch ``brain_colab_lease_enabled``, refuses misconfigured
    token reuse with ``BRAIN_SHARED_TOKEN``, and compares bearer tokens in
    constant time via :func:`hmac.compare_digest`.
    """
    settings = get_settings()
    if not settings.brain_colab_lease_enabled:
        raise HTTPException(status_code=503, detail="Colab leasing is disabled")
    expected = settings.brain_colab_worker_token
    if not expected:
        raise HTTPException(status_code=503, detail="BRAIN_COLAB_WORKER_TOKEN is not set")
    if settings.brain_shared_token and hmac.compare_digest(
        expected.encode("utf-8"),
        settings.brain_shared_token.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=503,
            detail="BRAIN_COLAB_WORKER_TOKEN must be distinct from BRAIN_SHARED_TOKEN",
        )
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="missing or invalid Authorization bearer header")
    if settings.brain_shared_token and hmac.compare_digest(
        token.encode("utf-8"),
        settings.brain_shared_token.encode("utf-8"),
    ):
        raise HTTPException(status_code=401, detail="BRAIN_SHARED_TOKEN is not valid for /colab/*")
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="invalid Colab worker token")

