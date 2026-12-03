"""
Security helpers: session authentication, role-based access control
decorators and CSRF protection.

- Passwords are hashed with Werkzeug (scrypt/pbkdf2), never stored in clear text.
- CSRF: a per-session token is embedded in every form and validated on every
  POST/PUT/DELETE request (form field `csrf_token` or header `X-CSRF-Token`).
"""
import hmac
import secrets
from functools import wraps

from flask import current_app, has_request_context, jsonify, redirect, request, session, url_for

from app.extensions import db

CSRF_SESSION_KEY = "_csrf_token"


# --------------------------------------------------------------------------
# CSRF
# --------------------------------------------------------------------------
def get_csrf_token() -> str:
    """Return the CSRF token for the current session, creating it if needed."""
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_hex(32)
        session[CSRF_SESSION_KEY] = token
    return token


def csrf_valid() -> bool:
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
    expected = session.get(CSRF_SESSION_KEY, "")
    if not expected or not sent:
        return False
    return hmac.compare_digest(sent, expected)


def register_csrf_protection(app):
    """Validate CSRF token for every state-changing request when not testing."""

    @app.before_request
    def _check_csrf():
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            # Endpoints that authenticate with a JSON API key could be added here.
            if request.blueprint == "auth" and request.endpoint == "auth.login":
                pass  # login form also carries the token; still validated below
            if not csrf_valid():
                wants_json = (
                    request.is_json
                    or request.headers.get("X-Requested-With") == "XMLHttpRequest"
                    or request.path.startswith("/api/")
                )
                if wants_json:
                    return jsonify(ok=False, error="Invalid or missing CSRF token."), 400
                return jsonify(ok=False, error="Invalid or missing CSRF token."), 400
        return None


# --------------------------------------------------------------------------
# Session auth + RBAC
# --------------------------------------------------------------------------
def current_user():
    """Return the logged-in User row (or None). Cached per request.
    Outside a request context (CLI/tests) there is no session -> None."""
    from flask import g

    if not has_request_context():
        return None
    if session.get("user_id") is None:
        return None
    if getattr(g, "_current_user", None) is None:
        from app.models import User

        g._current_user = db.session.get(User, session["user_id"])
        if g._current_user is None:
            session.clear()
    return g._current_user


def login_user(user_row) -> None:
    """Persist the user in the Flask session and rotate the CSRF token."""
    session.clear()
    session["user_id"] = user_row.user_id
    session["username"] = user_row.username
    session["role"] = user_row.role
    session.permanent = True
    session[CSRF_SESSION_KEY] = secrets.token_hex(32)  # rotate on login


def logout_user() -> None:
    session.clear()


def login_required(view):
    """Decorator: redirect anonymous users to the login page (or 401 for JSON)."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            if (
                request.is_json
                or request.headers.get("X-Requested-With") == "XMLHttpRequest"
                or request.path.startswith("/api/")
            ):
                return jsonify(ok=False, error="Authentication required."), 401
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)

    return wrapper


def admin_required(view):
    """Decorator: require an authenticated ADMIN user."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            if (
                request.is_json
                or request.headers.get("X-Requested-With") == "XMLHttpRequest"
                or request.path.startswith("/api/")
            ):
                return jsonify(ok=False, error="Authentication required."), 401
            return redirect(url_for("auth.login", next=request.path))
        if user.role != "ADMIN":
            if (
                request.is_json
                or request.headers.get("X-Requested-With") == "XMLHttpRequest"
                or request.path.startswith("/api/")
            ):
                return jsonify(ok=False, error="Administrator role required."), 403
            from flask import abort

            abort(403)
        return view(*args, **kwargs)

    return wrapper


def api_csrf_exempt(view):
    """Mark a view as exempt from CSRF (e.g. webhooks). Use sparingly."""
    view._csrf_exempt = True
    return view
