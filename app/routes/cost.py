"""Cost optimization page: analysis, savings, right-sizing, budget."""
from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import select

from app.extensions import db
from app.models import AwsAccount, CostRecord
from app.security import admin_required, login_required
from app.services import audit_service, cost_service

cost_bp = Blueprint("cost", __name__)


@cost_bp.route("/cost")
@login_required
def page():
    account_id = _account_arg()
    overview = cost_service.cost_overview(account_id)
    rightsizing = cost_service.right_sizing_candidates(account_id)
    accounts = db.session.scalars(select(AwsAccount).order_by(AwsAccount.account_id)).all()
    return render_template(
        "cost_optimization.html",
        overview=overview,
        rightsizing=rightsizing,
        accounts=[a.to_dict() for a in accounts],
        selected_account=account_id,
    )


@cost_bp.route("/api/cost/overview")
@login_required
def overview_json():
    account_id = _account_arg()
    overview = cost_service.cost_overview(account_id)
    # make it JSON-serialisable (already plain dicts except datetime keys?)
    return jsonify(ok=True, overview=overview)


def _account_arg() -> int | None:
    try:
        raw = request.args.get("account_id")
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


@cost_bp.route("/api/cost/budget", methods=["POST"])
@admin_required
def set_budget():
    """Store budget + idle thresholds (shared endpoint)."""
    from app.services import settings_service

    result = settings_service.update_budget_and_thresholds(request.get_json(silent=True) or request.form)
    if result.get("error"):
        return jsonify(ok=False, error=result["error"]), 400
    audit_service.record_for_current_user("BUDGET_UPDATED",
                                          detail=settings_service.get_idle_thresholds())
    return jsonify(ok=True, message="Budget and thresholds saved.")


@cost_bp.route("/api/cost/daily")
@login_required
def daily():
    account_id = _account_arg()
    days = 30
    try:
        days = max(1, min(int(request.args.get("days", 30)), 365))
    except (TypeError, ValueError):
        pass
    from app.services.cost_service import daily_totals, load_cost_frame

    frame = load_cost_frame(account_id, days=days)
    return jsonify(ok=True, daily=daily_totals(frame),
                   has_data=not frame.empty)


@cost_bp.route("/api/cost/has-billing-data")
@login_required
def has_billing():
    exists = db.session.query(CostRecord.cost_id).first() is not None
    return jsonify(ok=True, has_billing_data=exists)
