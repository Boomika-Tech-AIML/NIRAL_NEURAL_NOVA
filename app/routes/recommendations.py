"""Recommendations: list, approve/reject (admin), EC2 stop/restart actions."""
from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import select

from app.extensions import db
from app.models import Recommendation
from app.security import admin_required, login_required
from app.services import audit_service, ec2_actions
from app.utils import sanitize_str, utcnow

rec_bp = Blueprint("rec", __name__)


@rec_bp.route("/recommendations")
@login_required
def page():
    status_filter = sanitize_str(request.args.get("status"), 20)
    stmt = select(Recommendation).order_by(Recommendation.recommendation_id.desc())
    if status_filter and status_filter in ("NEW", "REVIEWED", "APPROVED", "REJECTED", "IMPLEMENTED"):
        stmt = stmt.where(Recommendation.status == status_filter)
    recs = db.session.scalars(stmt).all()
    return render_template(
        "recommendations.html",
        recommendations=[r.to_dict() for r in recs],
        status_filter=status_filter,
    )


@rec_bp.route("/api/recommendations/list")
@login_required
def list_json():
    status_filter = sanitize_str(request.args.get("status"), 20)
    stmt = select(Recommendation).order_by(Recommendation.recommendation_id.desc()).limit(200)
    if status_filter and status_filter in ("NEW", "REVIEWED", "APPROVED", "REJECTED", "IMPLEMENTED"):
        stmt = stmt.where(Recommendation.status == status_filter)
    recs = db.session.scalars(stmt).all()
    return jsonify(ok=True, recommendations=[r.to_dict() for r in recs])


def _set_status(recommendation_id: int, new_status: str, admin_user) -> dict:
    rec = db.session.get(Recommendation, recommendation_id)
    if rec is None:
        return {"ok": False, "error": "Recommendation not found."}
    if rec.status in ("REJECTED", "IMPLEMENTED"):
        return {"ok": False, "error": f"Recommendation already {rec.status.lower()}; status can no longer change."}
    rec.status = new_status
    rec.reviewed_at = utcnow()
    audit_service.record(
        f"RECOMMENDATION_{new_status}",
        user_id=admin_user.user_id, username=admin_user.username,
        resource_type="EC2" if rec.resource_id else None,
        resource_ref=str(rec.resource_id) if rec.resource_id else None,
        detail={"recommendation_id": rec.recommendation_id, "title": rec.title,
                "type": rec.recommendation_type,
                "estimated_monthly_saving": float(rec.estimated_monthly_saving or 0)},
    )
    db.session.commit()
    return {"ok": True, "recommendation": rec.to_dict(),
            "message": f"Recommendation #{rec.recommendation_id} {new_status.lower()}."}


@rec_bp.route("/api/recommendations/<int:recommendation_id>/approve", methods=["POST"])
@admin_required
def approve(recommendation_id: int):
    from app.security import current_user

    result = _set_status(recommendation_id, "APPROVED", current_user())
    return (jsonify(**result), 200) if result["ok"] else (jsonify(**result), 400)


@rec_bp.route("/api/recommendations/<int:recommendation_id>/reject", methods=["POST"])
@admin_required
def reject(recommendation_id: int):
    from app.security import current_user

    result = _set_status(recommendation_id, "REJECTED", current_user())
    return (jsonify(**result), 200) if result["ok"] else (jsonify(**result), 400)


@rec_bp.route("/api/recommendations/<int:recommendation_id>/implement", methods=["POST"])
@admin_required
def implement(recommendation_id: int):
    """Mark a non-actionable recommendation (e.g. RIGHTSIZE) as implemented."""
    from app.security import current_user

    rec = db.session.get(Recommendation, recommendation_id)
    if rec is None:
        return jsonify(ok=False, error="Recommendation not found."), 404
    if rec.recommendation_type == "REVIEW_IDLE":
        return jsonify(ok=False, error=(
            "Idle recommendations are implemented through the Stop/Restart EC2 action "
            "(use the action buttons) so the real AWS change is audited.")), 400
    rec.status = "IMPLEMENTED"
    rec.reviewed_at = utcnow()
    audit_service.record_for_current_user("RECOMMENDATION_IMPLEMENTED",
                                          resource_ref=str(rec.resource_id or ""),
                                          detail={"recommendation_id": rec.recommendation_id})
    db.session.commit()
    return jsonify(ok=True, message="Recommendation marked as implemented.",
                   recommendation=rec.to_dict())


# ---------------------------------------------------------------------------
# Real EC2 actions (explicit confirmation; admin only; audited)
# ---------------------------------------------------------------------------
@rec_bp.route("/api/ec2/<int:resource_id>/stop", methods=["POST"])
@admin_required
def stop_instance(resource_id: int):
    from app.security import current_user

    data = request.get_json(silent=True) or request.form or {}
    result = ec2_actions.execute_ec2_action(
        resource_id, "STOP", data.get("confirm_resource_id"), current_user())
    return (jsonify(ok=True, message=result["message"]), 200) if result["ok"] \
        else (jsonify(ok=False, error=result["error"]), 400)


@rec_bp.route("/api/ec2/<int:resource_id>/start", methods=["POST"])
@admin_required
def start_instance(resource_id: int):
    from app.security import current_user

    data = request.get_json(silent=True) or request.form or {}
    result = ec2_actions.execute_ec2_action(
        resource_id, "START", data.get("confirm_resource_id"), current_user())
    return (jsonify(ok=True, message=result["message"]), 200) if result["ok"] \
        else (jsonify(ok=False, error=result["error"]), 400)
