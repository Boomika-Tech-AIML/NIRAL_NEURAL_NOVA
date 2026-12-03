"""Activity history / audit log page."""
import sqlalchemy as sa
from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import or_, select

from app.extensions import db
from app.models import AuditLog
from app.security import login_required
from app.utils import parse_int, sanitize_str

history_bp = Blueprint("history", __name__)


@history_bp.route("/history")
@login_required
def page():
    q = sanitize_str(request.args.get("q"), 60)
    action = sanitize_str(request.args.get("action"), 60)
    page_num = max(1, parse_int(request.args.get("page"), 1) or 1)
    per_page = 25

    stmt = select(AuditLog).order_by(AuditLog.log_id.desc())
    count_stmt = select(sa.func.count(AuditLog.log_id))
    if q:
        like = f"%{q}%"
        cond = or_(
            AuditLog.username.ilike(like),
            AuditLog.resource_ref.ilike(like),
            AuditLog.detail.ilike(like),
            AuditLog.action.ilike(like),
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if action:
        stmt = stmt.where(AuditLog.action == action)
        count_stmt = count_stmt.where(AuditLog.action == action)

    total = db.session.scalar(count_stmt) or 0
    logs = db.session.scalars(stmt.limit(per_page).offset((page_num - 1) * per_page)).all()
    actions = [a for (a,) in db.session.execute(
        select(AuditLog.action).distinct().order_by(AuditLog.action)
    ).all()]
    pages = max(1, (total + per_page - 1) // per_page)

    return render_template(
        "history.html",
        logs=[l.to_dict() for l in logs],
        actions=actions,
        filters={"q": q, "action": action, "page": page_num},
        total=total,
        pages=pages,
    )


@history_bp.route("/api/history/list")
@login_required
def list_json():
    limit = min(parse_int(request.args.get("limit"), 50) or 50, 200)
    logs = db.session.scalars(
        select(AuditLog).order_by(AuditLog.log_id.desc()).limit(limit)
    ).all()
    return jsonify(ok=True, logs=[l.to_dict() for l in logs])
