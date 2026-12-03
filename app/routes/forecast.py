"""Cost forecasting page (Random Forest on daily spend)."""
from flask import Blueprint, jsonify, render_template, request

from app.security import admin_required, login_required
from app.services import audit_service, cost_service

forecast_bp = Blueprint("forecast", __name__)


@forecast_bp.route("/forecast")
@login_required
def page():
    # Show current billing history even before a forecast has been run
    frame = cost_service.load_cost_frame(None, days=90)
    return render_template(
        "forecast.html",
        history=cost_service.daily_totals(frame),
        has_billing=not frame.empty,
    )


@forecast_bp.route("/api/cost/forecast", methods=["POST"])
@admin_required
def run_forecast():
    from app.security import current_user

    data = request.get_json(silent=True) or {}
    horizon = 14
    try:
        if data.get("horizon_days"):
            horizon = max(1, min(int(data["horizon_days"]), 60))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="horizon_days must be an integer (1-60)."), 400
    account_id = data.get("account_id") or None

    result = cost_service.forecast_costs(account_id, horizon_days=horizon,
                                         trained_by=current_user().username)
    audit_service.record_for_current_user("COST_FORECAST_RUN",
                                          detail={"ok": result.get("ok"),
                                                  "horizon_days": horizon,
                                                  "status": result.get("status")})
    if not result.get("ok"):
        return jsonify(ok=False, error=result.get("message", "Forecast failed."), detail=result), 400
    return jsonify(ok=True, message=(
        f"Forecast ready: predicted {result['currency']} {result['forecast_total']:,.2f} "
        f"over the next {horizon} day(s) ({result['model']})."), result=result)
