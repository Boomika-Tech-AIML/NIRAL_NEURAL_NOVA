"""Authentication: login, registration (bootstrap first admin), logout."""
from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for

from app.extensions import db
from app.models import User
from app.security import login_required, login_user, logout_user
from app.services import audit_service
from app.utils import sanitize_str, utcnow

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    users_exist = db.session.query(User.user_id).first() is not None
    if request.method == "POST":
        username = sanitize_str(request.form.get("username"), 64)
        password = str(request.form.get("password") or "")
        user = db.session.query(User).filter_by(username=username).first()
        if user is None or not user.check_password(password):
            audit_service.record("LOGIN_FAILED", username=username or "-")
            return render_template(
                "auth/login.html",
                error="Invalid username or password.",
                users_exist=users_exist,
            ), 401
        if not user.is_active:
            return render_template(
                "auth/login.html",
                error="This account is disabled. Contact an administrator.",
                users_exist=users_exist,
            ), 403
        user.last_login_at = utcnow()
        db.session.commit()
        login_user(user)
        audit_service.record("LOGIN", user_id=user.user_id, username=user.username)
        next_url = request.args.get("next") or url_for("dashboard.index")
        return redirect(next_url)

    if not users_exist:
        return redirect(url_for("auth.register"))
    return render_template("auth/login.html", users_exist=users_exist)


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    users_exist = db.session.query(User.user_id).first() is not None
    if request.method == "POST":
        username = sanitize_str(request.form.get("username"), 64)
        email = sanitize_str(request.form.get("email"), 120)
        password = str(request.form.get("password") or "")
        confirm = str(request.form.get("confirm_password") or "")
        errors = []
        if not username or len(username) < 3:
            errors.append("Username must be at least 3 characters.")
        if "@" not in email or "." not in email.split("@")[-1]:
            errors.append("A valid email address is required.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if users_exist:
            errors.append("Registration is closed: an administrator already exists. "
                          "New users are created in the Admin Panel.")
        if errors:
            return render_template("auth/register.html", errors=errors, users_exist=users_exist), 400
        if db.session.query(User).filter_by(username=username).first():
            return render_template("auth/register.html", errors=["Username already exists."], users_exist=users_exist), 400
        if db.session.query(User).filter_by(email=email).first():
            return render_template("auth/register.html", errors=["Email already registered."], users_exist=users_exist), 400

        user = User(
            username=username,
            email=email,
            role="ADMIN" if not users_exist else "VIEWER",
            is_active=True,
            created_at=utcnow(),
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        audit_service.record("USER_REGISTERED", username=username,
                             detail={"role": user.role, "bootstrap_admin": not users_exist})
        login_user(user)
        return redirect(url_for("dashboard.index"))

    return render_template("auth/register.html", users_exist=users_exist)


@auth_bp.route("/logout", methods=["POST", "GET"])
def logout():
    from app.security import current_user

    user = current_user()
    if user:
        audit_service.record("LOGOUT", user_id=user.user_id, username=user.username)
    logout_user()
    return redirect(url_for("auth.login"))


@auth_bp.route("/api/auth/session")
@login_required
def session_info():
    from app.security import current_user

    user = current_user()
    return jsonify(ok=True, user=user.to_dict(), csrf_token=session.get("_csrf_token"))
