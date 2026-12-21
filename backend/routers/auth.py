import hashlib
import logging

from fastapi import APIRouter, Depends, HTTPException, Response, Request
from sqlalchemy.orm import Session as DBSession

from backend.config import settings
from backend.dependencies import get_db
from backend.services.audit_service import AuditService, client_ip
from backend.services.auth_service import AuthService, hash_password, verify_password
from backend.schemas.auth import ChangePasswordRequest, LoginRequest, UserResponse
from backend.utils.rate_limit import (
    LoginRateLimited,
    release_ip_slot,
    reserve_login_attempt,
    reset_attempts,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger(__name__)


def _cookie_secure(request: Request) -> bool:
    """Secure when HTTPS_ENABLED is set, or when the browser really used https.

    uvicorn rewrites the scheme from X-Forwarded-Proto only for trusted proxies
    (--forwarded-allow-ips, loopback by default), so request.url.scheme reflects the client's scheme.
    """
    return settings.https_enabled or request.url.scheme == "https"


def get_auth_service(db: DBSession = Depends(get_db)) -> AuthService:
    return AuthService(db)


def get_current_user(request: Request, auth: AuthService = Depends(get_auth_service)):
    token = request.cookies.get("session_token")
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = auth.validate_session(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    return user


def _record_lockout(db: DBSession, email: str, ip, exc: LoginRateLimited) -> None:
    """Audit and log a lockout once, when it starts (not for each blocked request)."""
    email_hash = hashlib.sha256(email.lower().strip().encode("utf-8")).hexdigest()[:12]
    logger.warning(
        "Login lockout started: bucket=%s ip=%s email_hash=%s seconds=%s",
        exc.bucket, ip, email_hash, exc.retry_after - 1,
    )
    AuditService(db).record(
        "auth.login_locked", user_email=email, ip_address=ip,
        detail={"bucket": exc.bucket, "lockout_seconds": exc.retry_after - 1},
    )


@router.post("/login")
def login(
    data: LoginRequest,
    response: Response,
    request: Request,
    auth: AuthService = Depends(get_auth_service),
    db: DBSession = Depends(get_db),
):
    ip = client_ip(request)
    limited = settings.login_rate_limit_enabled
    if limited:
        # Atomically checks both buckets and reserves this attempt (email and IP)
        # before the password is verified, so parallel guesses cannot slip past
        # the limit. Raises 429 with Retry-After. Unknown emails count too.
        # A failure simply keeps the reserved slot used.
        try:
            reserve_login_attempt(data.email, ip)
        except LoginRateLimited as exc:
            if exc.new_lockout:
                _record_lockout(db, data.email, ip, exc)
            raise
    user = auth.authenticate(data.email, data.password)
    if not user:
        AuditService(db).record("auth.login_failed", user_email=data.email, ip_address=ip)
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if limited:
        reset_attempts(data.email)
        release_ip_slot(ip)  # a success gives back its one IP slot; the bucket is not cleared
    token = auth.create_session(user.id)
    AuditService(db).record("auth.login", user=user, ip_address=client_ip(request))
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=True,
        samesite="strict",
        secure=_cookie_secure(request),
        path="/api",
        max_age=86400,  # 24 hours
    )
    return {"message": "Login successful"}


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    auth: AuthService = Depends(get_auth_service),
    db: DBSession = Depends(get_db),
):
    token = request.cookies.get("session_token")
    if token:
        user = auth.validate_session(token)
        if user:
            AuditService(db).record("auth.logout", user=user, ip_address=client_ip(request))
        auth.delete_session(token)
    response.delete_cookie(
        "session_token",
        httponly=True,
        samesite="strict",
        secure=_cookie_secure(request),
        path="/api",
    )
    return {"message": "Logout successful"}


@router.get("/me", response_model=UserResponse)
def get_me(user=Depends(get_current_user)):
    return user


@router.post("/change-password")
def change_password(
    data: ChangePasswordRequest,
    request: Request,
    user=Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Change the current user's password.

    Requires the current password for verification. Failed attempts go through
    the same login throttle as ``/login`` (per email and per client IP).
    """
    ip = client_ip(request)
    limited = settings.login_rate_limit_enabled
    if limited:
        try:
            reserve_login_attempt(user.email, ip)
        except LoginRateLimited as exc:
            if exc.new_lockout:
                _record_lockout(db, user.email, ip, exc)
            raise
    if not verify_password(data.current_password, user.password_hash):
        AuditService(db).record(
            "auth.password_change_failed",
            user=user,
            resource_type="user",
            resource_id=user.id,
            ip_address=ip,
        )
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if limited:
        reset_attempts(user.email)
        release_ip_slot(ip)
    user.password_hash = hash_password(data.new_password)
    db.commit()
    AuditService(db).record(
        "auth.password_change", user=user, resource_type="user", resource_id=user.id,
        ip_address=ip,
    )
    return {"message": "Password changed successfully"}
