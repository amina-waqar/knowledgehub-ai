"""
Who may upload into a workspace, checked at two moments:

 1. Before the request body is read (preflight). An unauthenticated or
    unauthorised client is refused without a byte of its upload being parsed
    or spooled to disk.
 2. Again inside the ingestion transaction (recheck): right after the
    workspace lock is taken, and once more just before the commit. A request
    can wait in a queue for a minute; whoever was removed or demoted
    meanwhile must not get their data stored.

Both use the same rules as the ordinary request dependencies (get_current_user,
get_membership, require_role) and read the current rows, never cached objects.
"""
from typing import Optional

from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

import models
from config import settings
from workspaces import ROLE_RANK

REQUIRED_ROLE = models.WorkspaceRole.ADMIN

# Imported lazily by callers to avoid a circular import: IngestError lives in log_ingestion.


def _error(status: int, detail: str, code: str, headers: Optional[dict] = None):
    from log_ingestion import IngestError

    return IngestError(status, detail, headers=headers, code=code)


def _unauthorised(detail: str):
    return _error(401, detail, "not_authenticated", headers={"WWW-Authenticate": "Bearer"})


def check_workspace_access(db: Session, user_id: int, workspace_id: int) -> None:
    """Raises IngestError unless this user may upload into this workspace right now."""
    user = db.execute(select(models.User.id, models.User.is_admin).where(models.User.id == user_id)).first()
    if user is None:
        raise _unauthorised("User not found")

    role = db.scalar(
        select(models.WorkspaceMember.role).where(
            models.WorkspaceMember.user_id == user_id, models.WorkspaceMember.workspace_id == workspace_id
        )
    )
    if role is None:
        # Same answer as for a workspace that does not exist, so ids cannot be probed.
        raise _error(404, "Workspace not found.", "workspace_not_found")
    if ROLE_RANK.get(role, -1) < ROLE_RANK[REQUIRED_ROLE]:
        raise _error(403, f"This action requires the {REQUIRED_ROLE} role in this workspace.", "insufficient_role")
    if settings.UPLOADS_REQUIRE_GLOBAL_ADMIN and not user.is_admin:
        raise _error(403, "Not enough permissions (admin required)", "admin_required")


def preflight(db: Session, authorization: Optional[str], workspace_header: Optional[str]) -> None:
    """The checks that can run before the body is read. Raises IngestError."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorised("Not authenticated")
    try:
        payload = jwt.decode(token.strip(), settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except JWTError:
        raise _unauthorised("Could not validate credentials") from None
    username, user_id = payload.get("sub"), payload.get("user_id")
    if username is None or not isinstance(user_id, int):
        raise _unauthorised("Invalid token payload")
    stored = db.scalar(select(models.User.username).where(models.User.id == user_id))
    if stored is None or stored != username:
        raise _unauthorised("User not found")

    if workspace_header is not None:
        try:
            workspace_id = int(workspace_header)
        except ValueError:
            raise _error(422, "X-Workspace-Id must be a number.", "invalid_workspace_header") from None
    else:
        # Without the header the user's first workspace is used, like get_membership.
        workspace_id = db.scalar(
            select(models.WorkspaceMember.workspace_id)
            .where(models.WorkspaceMember.user_id == user_id)
            .order_by(models.WorkspaceMember.workspace_id)
        )
        if workspace_id is None:
            raise _error(404, "Workspace not found.", "workspace_not_found")
    check_workspace_access(db, user_id, workspace_id)
