"""Admin panel: user management, system status."""
import sqlalchemy as sa
from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import select

from app.extensions import db
from app.models import (
    AuditLog,
    AwsAccount,
    CloudResource,
    MlPrediction,
    ModelTrainingRun,
    ResourceMetric,
    User,
)
from app.security import admin_required, current_user
from app.services import audit_service
from app.utils import sanitize_str, utcnow

admin_bp = Blueprint("admin", __name__)


@admin_bp.route("/admin")
@admin_required
def page():
    users = db.session.scalars(select(User).order_by(User.user_id)).all()
    stats = {
        "users": db.session.scalar(select(sa.func.count(User.user_id))) or 0,
        "aws_accounts": db.session.scalar(select(sa.func.count(AwsAccount.account_id))) or 0,
        "resources": db.session.scalar(select(sa.func.count(CloudResource.resource_id))) or 0,
        "metric_rows": db.session.scalar(select(sa.func.count(ResourceMetric.metric_id))) or 0,
        "ml_predictions": db.session.scalar(select(sa.func.count(MlPrediction.prediction_id))) or 0,
        "training_runs": db.session.scalar(select(sa.func.count(ModelTrainingRun.run_id))) or 0,
    }
    recent_actions = db.session.scalars(
        select(AuditLog).order_by(AuditLog.log_id.desc()).limit(10)
    ).all()
    return render_template(
        "admin.html",
        users=[u.to_dict() for u in users],
        stats=stats,
        recent_actions=[a.to_dict() for a in recent_actions],
    )


@admin_bp.route("/api/admin/status")
@admin_required
def status():
    """System health: DB connectivity + table counts."""
    from sqlalchemy import text

    db_ok, db_error = True, None
    try:
        db.session.execute(text("SELECT 1"))
    except Exception as exc:
        db_ok, db_error = False, str(exc)
    return jsonify(
        ok=db_ok,
        database_ok=db_ok,
        database_error=db_error,
        stats={
            "users": db.session.scalar(select(sa.func.count(User.user_id))) or 0,
            "aws_accounts": db.session.scalar(select(sa.func.count(AwsAccount.account_id))) or 0,
            "resources": db.session.scalar(select(sa.func.count(CloudResource.resource_id))) or 0,
            "metric_rows": db.session.scalar(select(sa.func.count(ResourceMetric.metric_id))) or 0,
        },
    )


@admin_bp.route("/api/admin/users", methods=["POST"])
@admin_required
def create_user():
    admin = current_user()
    data = request.get_json(silent=True) or request.form
    username = sanitize_str(data.get("username"), 64)
    email = sanitize_str(data.get("email"), 120)
    password = str(data.get("password") or "")
    role = sanitize_str(data.get("role"), 10).upper() or "VIEWER"

    errors = []
    if len(username) < 3:
        errors.append("Username must be at least 3 characters.")
    if "@" not in email:
        errors.append("A valid email is required.")
    if len(password) < 8:
        errors.append("Password must be at least 8 characters.")
    if role not in ("ADMIN", "VIEWER"):
        errors.append("Role must be ADMIN or VIEWER.")
    if errors:
        return jsonify(ok=False, error="; ".join(errors)), 400
    if db.session.scalar(select(User.user_id).where(User.username == username).limit(1)):
        return jsonify(ok=False, error="Username already exists."), 400
    if db.session.scalar(select(User.user_id).where(User.email == email).limit(1)):
        return jsonify(ok=False, error="Email already registered."), 400

    user = User(username=username, email=email, role=role, is_active=True, created_at=utcnow())
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    audit_service.record("USER_CREATED", user_id=admin.user_id, username=admin.username,
                         detail={"new_user": username, "role": role})
    return jsonify(ok=True, message=f"User '{username}' created with role {role}.", user=user.to_dict())


@admin_bp.route("/api/admin/users/<int:user_id>/role", methods=["POST"])
@admin_required
def change_role(user_id: int):
    admin = current_user()
    data = request.get_json(silent=True) or request.form
    role = sanitize_str(data.get("role"), 10).upper()
    if role not in ("ADMIN", "VIEWER"):
        return jsonify(ok=False, error="Role must be ADMIN or VIEWER."), 400
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify(ok=False, error="User not found."), 404
    if user.user_id == admin.user_id:
        return jsonify(ok=False, error="You cannot change your own role."), 400
    user.role = role
    db.session.commit()
    audit_service.record("USER_ROLE_CHANGED", user_id=admin.user_id, username=admin.username,
                         detail={"user": user.username, "role": role})
    return jsonify(ok=True, message=f"Role of '{user.username}' set to {role}.", user=user.to_dict())


@admin_bp.route("/api/admin/users/<int:user_id>/active", methods=["POST"])
@admin_required
def toggle_active(user_id: int):
    admin = current_user()
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify(ok=False, error="User not found."), 404
    if user.user_id == admin.user_id:
        return jsonify(ok=False, error="You cannot disable your own account."), 400
    user.is_active = not user.is_active
    db.session.commit()
    audit_service.record("USER_STATUS_CHANGED", user_id=admin.user_id, username=admin.username,
                         detail={"user": user.username, "is_active": user.is_active})
    return jsonify(ok=True, message=f"User '{user.username}' {'enabled' if user.is_active else 'disabled'}.",
                   user=user.to_dict())


@admin_bp.route("/api/admin/users/<int:user_id>/password", methods=["POST"])
@admin_required
def reset_password(user_id: int):
    admin = current_user()
    data = request.get_json(silent=True) or request.form
    password = str(data.get("password") or "")
    if len(password) < 8:
        return jsonify(ok=False, error="Password must be at least 8 characters."), 400
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify(ok=False, error="User not found."), 404
    user.set_password(password)
    db.session.commit()
    audit_service.record("USER_PASSWORD_RESET", user_id=admin.user_id, username=admin.username,
                         detail={"user": user.username})
    return jsonify(ok=True, message=f"Password of '{user.username}' reset.")


@admin_bp.route("/api/admin/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def delete_user(user_id: int):
    admin = current_user()
    if user_id == admin.user_id:
        return jsonify(ok=False, error="You cannot delete your own account."), 400
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify(ok=False, error="User not found."), 404
    if user.role == "ADMIN":
        admins = db.session.scalar(select(sa.func.count(User.user_id)).where(User.role == "ADMIN")) or 0
        if admins <= 1:
            return jsonify(ok=False, error="Cannot delete the last administrator."), 400
    username = user.username
    db.session.delete(user)
    db.session.commit()
    audit_service.record("USER_DELETED", user_id=admin.user_id, username=admin.username,
                         detail={"deleted_user": username})
    return jsonify(ok=True, message=f"User '{username}' deleted.")
