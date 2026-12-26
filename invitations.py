"""
Invitation codes for invitation-only registration.

A code is 32 random bytes (256 bits) from the operating system, shown once to the
administrator who creates it. Only its SHA-256 is stored. With that much
randomness no salt or slow hash is needed to make the stored value unusable, and
a plain hash lets the code be looked up directly.

Redeeming is one conditional UPDATE: it succeeds for exactly one caller, only
while the code is unredeemed, unrevoked and unexpired. It runs inside the
transaction that creates the account (main.signup), so if the account cannot be
created the redemption is rolled back and the code is still good. Codes are never
written to logs.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

import models
from config import settings

PREFIX = "ll-inv-"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().encode("utf-8", "replace")).hexdigest()


def new_code() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def create(db: Session, created_by: Optional[int], hours: Optional[int], note: Optional[str]) -> tuple[models.Invitation, str]:
    hours = settings.INVITATION_DEFAULT_HOURS if hours is None else hours
    hours = max(1, min(hours, settings.INVITATION_MAX_HOURS))
    code = new_code()
    invitation = models.Invitation(
        code_hash=hash_code(code),
        note=(note or "").strip()[:200] or None,
        created_by=created_by,
        expires_at=utcnow() + timedelta(hours=hours),
    )
    db.add(invitation)
    db.flush()
    return invitation, code


def redeem(db: Session, code: str, user_id: int) -> bool:
    """Mark the code used by user_id. True for exactly one caller."""
    now = utcnow()
    result = db.execute(
        update(models.Invitation)
        .where(
            models.Invitation.code_hash == hash_code(code),
            models.Invitation.redeemed_at.is_(None),
            models.Invitation.revoked_at.is_(None),
            models.Invitation.expires_at > now,
        )
        .values(redeemed_at=now, redeemed_by=user_id)
    )
    return result.rowcount == 1


def status_of(invitation: models.Invitation, now: Optional[datetime] = None) -> str:
    now = now or utcnow()
    if invitation.redeemed_at is not None:
        return "redeemed"
    if invitation.revoked_at is not None:
        return "revoked"
    expires = invitation.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return "expired" if expires <= now else "active"
