from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from functools import wraps
from urllib.parse import urljoin, urlparse

from flask import abort, request
from flask_login import current_user, login_required


def roles_required(*roles: str):
    """Enforce authentication and role-based access control on a route."""

    def decorator(view_func):
        @wraps(view_func)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return view_func(*args, **kwargs)

        return wrapped

    return decorator


def enforce_store_access(store_id: int | None) -> None:
    """Abort with 403 if a store-scoped user tries to mutate another store."""
    if not current_user.is_authenticated:
        abort(401)
    if not current_user.can_access_store(store_id):
        abort(403)


def parse_int(value: str | None, default: int | None = None) -> int | None:
    """Safely parse an integer from form or query input."""
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return default


def parse_decimal(value: str | None, default: Decimal | None = None) -> Decimal | None:
    """Safely parse a Decimal monetary value."""
    if value is None or str(value).strip() == "":
        return default
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return default


def parse_date(value: str | None) -> date | None:
    """Safely parse an ISO YYYY-MM-DD date string."""
    if not value or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def is_safe_redirect_url(target: str | None) -> bool:
    """Ensure post-login redirect targets remain on the same host."""
    if not target:
        return False
    ref_url = urlparse(request.host_url)
    test_url = urlparse(urljoin(request.host_url, target))
    return test_url.scheme in {"http", "https"} and ref_url.netloc == test_url.netloc
