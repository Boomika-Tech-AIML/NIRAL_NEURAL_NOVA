"""Audit service - records every meaningful action with administrator,
action, resource and timestamp (requirement 8)."""
import json

from flask import has_request_context, request

from app.extensions import db
from app.models import AuditLog
from app.utils import utcnow


def record(
    action: str,
    user_id: int | None = None,
    username: str | None = None,
    resource_type: str | None = None,
    resource_ref: str | None = None,
    detail=None,
) -> None:
    entry = AuditLog(
        user_id=user_id,
        username=username,
        action=action[:64],
        resource_type=resource_type,
        resource_ref=str(resource_ref)[:150] if resource_ref is not None else None,
        detail=json.dumps(detail, default=str) if not isinstance(detail, str) else detail,
        ip_address=request.remote_addr if has_request_context() else None,
        created_at=utcnow(),
    )
    db.session.add(entry)
    db.session.commit()


def record_for_current_user(action: str, resource_type: str | None = None,
                            resource_ref=None, detail=None) -> None:
    from app.security import current_user

    user = current_user()
    record(
        action,
        user_id=user.user_id if user else None,
        username=user.username if user else "system",
        resource_type=resource_type,
        resource_ref=resource_ref,
        detail=detail,
    )
