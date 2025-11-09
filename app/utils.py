# app/utils.py
from functools import wraps
from flask import abort, request
from flask_login import current_user
from . import db
from .models import AuditLog

def roles_required(*allowed_roles):
    """
    Guard a view to specific roles. Does not alter existing flows.
    """
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                # Delegate to Flask-Login
                from flask_login import login_manager  # type: ignore
                return login_manager.unauthorized()  # type: ignore[attr-defined]
            if allowed_roles and getattr(current_user, "role", None) not in allowed_roles:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator

def log_action(actor_id, role, action, entity=None, entity_id=None, meta=None, ip=None):
    """Write a simple audit entry. Safe no-op on DB errors."""
    try:
        entry = AuditLog(
            actor_id=actor_id,
            actor_role=role,
            action=action,
            entity=entity,
            entity_id=entity_id,
            ip=ip or (request.remote_addr if request else None),
            meta=meta,
        )
        db.session.add(entry)
        db.session.commit()
    except Exception:
        db.session.rollback()
