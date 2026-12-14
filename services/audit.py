from __future__ import annotations

from flask import has_request_context, request
from flask_login import current_user

from extensions import db
from models import AuditLog, User


def record_audit(
    action: str,
    entity_type: str,
    entity_id: str | int = "",
    details: str = "",
    user: User | None = None,
) -> AuditLog:
    """Append an audit log entry to the current database session."""
    actor = user
    if actor is None and has_request_context() and getattr(current_user, "is_authenticated", False):
        actor = current_user

    ip_addr = ""
    if has_request_context():
        forwarded_for = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        ip_addr = forwarded_for or (request.remote_addr or "")

    entry = AuditLog(
        user_id=actor.id if actor else None,
        username=actor.username if actor else "system",
        action=action[:64],
        entity_type=entity_type[:64],
        entity_id=str(entity_id)[:64] if entity_id is not None else "",
        details=details[:500],
        ip_address=ip_addr[:64],
    )
    db.session.add(entry)
    return entry
