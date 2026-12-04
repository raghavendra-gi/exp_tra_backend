"""
"Forgot password" logic: one e-mail carries BOTH a 6-digit code and a link token.

Safety rules (each is checked by tests/test_password_reset.py):
  * Only keyed hashes (HMAC-SHA256 with SECRET_KEY) are stored - never the code or the token.
    A plain hash of a 6-digit code could be reversed instantly if the table ever leaked.
  * Everything lives in the database (not in memory), so it survives Render restarts / sleep.
  * A request expires after RESET_EXPIRE_MINUTES, works once, and using the code OR the link
    cancels the other.
  * The code allows MAX_ATTEMPTS guesses in total. An attempt is "spent" with one atomic UPDATE
    BEFORE the code is compared, so parallel requests cannot exceed the limit.
  * A new request voids the older ones; at most one per RESEND_COOLDOWN_SECONDS and
    MAX_REQUESTS_PER_HOUR per account (counted from the table).
"""
import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Optional, Tuple

from sqlalchemy import func, update, delete
from sqlalchemy.orm import Session

import models
from config import settings
from timeutil import utcnow

MAX_ATTEMPTS = 5
RESEND_COOLDOWN_SECONDS = 60
MAX_REQUESTS_PER_HOUR = 5

# The same text is returned whether or not the account exists, so nobody can probe for usernames.
GENERIC_REQUEST_MESSAGE = "If an account matches, a reset code has been sent to its e-mail address."
INVALID_MESSAGE = "This code or link is invalid or has expired. Please request a new one."
PASSWORD_MIN = 8
PASSWORD_MAX_BYTES = 72          # bcrypt ignores everything after 72 bytes


def _digest(*parts) -> str:
    message = ":".join(str(p) for p in parts).encode("utf-8")
    return hmac.new(settings.secret_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def hash_code(user_id: int, code: str) -> str:
    return _digest("code", user_id, code)


def hash_link_token(token: str) -> str:
    return _digest("link", token)


def password_problem(password: str) -> Optional[str]:
    """Why the new password is not acceptable, or None if it is fine."""
    if len(password or "") < PASSWORD_MIN:
        return f"Use at least {PASSWORD_MIN} characters for the password"
    if len(password.encode("utf-8")) > PASSWORD_MAX_BYTES:
        return "The password is too long (72 characters at most)"
    return None


def mask_identifier(value: Optional[str]) -> str:
    """For the server log only: 'raghavendra@gmail.com' -> 'ra***@gmail.com', 'emp1' -> 'em***'."""
    name, at, domain = (value or "").strip().partition("@")
    shown = name[:2] if len(name) > 2 else name[:1]
    return f"{shown}***{at}{domain}"


def find_user(db: Session, identifier: Optional[str]) -> Optional[models.User]:
    """Username first, then e-mail; letter case ignored (login ignores it too)."""
    ident = (identifier or "").strip().lower()
    if not ident or len(ident) > 100:
        return None
    user = db.query(models.User).filter(func.lower(models.User.username) == ident).first()
    if user:
        return user
    return db.query(models.User).filter(func.lower(models.User.email) == ident).first()


def issue(db: Session, user: models.User) -> Optional[Tuple[str, str]]:
    """
    Create a reset request. Returns (code, link_token) to put in the e-mail,
    or None when the account is being asked too often (nothing is sent then).
    """
    now = utcnow()
    T = models.PasswordResetToken

    last = db.query(func.max(T.created_at)).filter(T.user_id == user.id).scalar()
    if last and (now - last).total_seconds() < RESEND_COOLDOWN_SECONDS:
        return None
    in_last_hour = db.query(func.count(T.id)).filter(
        T.user_id == user.id, T.created_at > now - timedelta(hours=1)).scalar()
    if in_last_hour >= MAX_REQUESTS_PER_HOUR:
        return None

    # Older unused requests stop working the moment a new one is made.
    db.query(T).filter(T.user_id == user.id, T.used_at.is_(None)).update(
        {"used_at": now}, synchronize_session=False)

    code = f"{secrets.randbelow(10 ** 6):06d}"
    link_token = secrets.token_urlsafe(32)
    db.add(T(
        user_id=user.id,
        code_hash=hash_code(user.id, code),
        link_hash=hash_link_token(link_token),
        expires_at=now + timedelta(minutes=settings.reset_expire_minutes),
    ))
    db.commit()
    return code, link_token


def _mark_used(db: Session, row_id: int, now) -> bool:
    """Atomically claim a request. False if somebody used/voided it a moment earlier."""
    T = models.PasswordResetToken
    res = db.execute(update(T).where(T.id == row_id, T.used_at.is_(None)).values(used_at=now))
    return res.rowcount == 1


def claim_with_link(db: Session, token: str) -> Optional[models.User]:
    """The link path. The user whose request this is - already marked used (not yet committed)."""
    T = models.PasswordResetToken
    now = utcnow()
    row = db.query(T).filter(
        T.link_hash == hash_link_token(token.strip()), T.used_at.is_(None), T.expires_at > now).first()
    if not row or not _mark_used(db, row.id, now):
        return None
    return db.get(models.User, row.user_id)


def claim_with_code(db: Session, identifier: str, code: str) -> Optional[models.User]:
    """The code path. Spends one attempt first (committed), then compares."""
    T = models.PasswordResetToken
    user = find_user(db, identifier)
    if not user:
        return None
    now = utcnow()
    row = db.query(T).filter(
        T.user_id == user.id, T.used_at.is_(None), T.expires_at > now,
    ).order_by(T.id.desc()).first()
    if not row:
        return None

    spent = db.execute(update(T).where(
        T.id == row.id, T.used_at.is_(None), T.expires_at > now, T.attempts < MAX_ATTEMPTS,
    ).values(attempts=T.attempts + 1))
    db.commit()                      # the spent attempt must survive even if the code is wrong
    if spent.rowcount != 1:
        return None

    if not hmac.compare_digest(row.code_hash, hash_code(user.id, code)):
        return None
    if not _mark_used(db, row.id, now):
        return None
    return user


def void_all_for(db: Session, user_id: int) -> None:
    T = models.PasswordResetToken
    db.query(T).filter(T.user_id == user_id, T.used_at.is_(None)).update(
        {"used_at": utcnow()}, synchronize_session=False)


def purge_old_tokens(db: Session) -> int:
    """Called at start-up: rows older than a day are of no use any more."""
    res = db.execute(delete(models.PasswordResetToken).where(
        models.PasswordResetToken.created_at < utcnow() - timedelta(days=1)))
    db.commit()
    return res.rowcount or 0
