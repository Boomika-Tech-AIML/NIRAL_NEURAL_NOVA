"""Idle resource detection page + API."""
from flask import Blueprint, jsonify, render_template, request

from app.security import admin_required, login_required
from app.services import audit_service, idle_service, settings_service

idle_bp = Blueprint("idle", __name__)


@idle_bp.route("/idle")
@login_required
def page():
    # read-only classification for initial render (no recommendations created)
    thresholds = idle_service.get_idle_thresholds()
    from sqlalchemy import select

    from app.extensions import db
    from app.models import CloudResource

    resources = db.session.scalars(
        select(CloudResource).where(CloudResource.resource_state != "TERMINATED")
    ).all()
    results = [idle_service.classify_resource(r, thresholds) for r in resources]
    for x in results:
        x.pop("resource", None)
    return render_template(
        "idle.html",
        results=sorted(results, key=lambda r: (r["classification"] != "IDLE",
                                               r["classification"] != "UNDERUTILIZED")),
        thresholds=thresholds,
    )


@idle_bp.route("/api/idle/run", methods=["POST"])
@admin_required
def run():
    """Full detection run: persists recommendations + alerts."""
    data = request.get_json(silent=True) or {}
    thresholds = idle_service.get_idle_thresholds()
    if data.get("cpu_threshold") is not None:
        try:
            thresholds["cpu_pct"] = float(data["cpu_threshold"])
            assert 0 < thresholds["cpu_pct"] <= 100
        except (TypeError, ValueError, AssertionError):
            return jsonify(ok=False, error="Invalid CPU threshold (must be 1-100)."), 400
    if data.get("memory_threshold") is not None:
        try:
            thresholds["memory_pct"] = float(data["memory_threshold"])
            assert 0 < thresholds["memory_pct"] <= 100
        except (TypeError, ValueError, AssertionError):
            return jsonify(ok=False, error="Invalid memory threshold (must be 1-100)."), 400
    if data.get("lookback_days") is not None:
        try:
            thresholds["lookback_days"] = int(data["lookback_days"])
            assert 1 <= thresholds["lookback_days"] <= 90
        except (TypeError, ValueError, AssertionError):
            return jsonify(ok=False, error="Lookback must be 1-90 days."), 400

    account_id = data.get("account_id") or None
    summary = idle_service.run_idle_detection(account_id, thresholds)
    for item in summary["results"]:
        item.pop("resource", None)
        item["window_start"] = item.get("window_start").isoformat(sep=" ", timespec="seconds") if item.get("window_start") else None
        item["window_end"] = item.get("window_end").isoformat(sep=" ", timespec="seconds") if item.get("window_end") else None

    audit_service.record_for_current_user(
        "IDLE_DETECTION_RUN",
        detail={"checked": summary["checked"], "idle": summary["idle"],
                "underutilized": summary["underutilized"],
                "thresholds": {k: thresholds[k] for k in ("cpu_pct", "memory_pct", "lookback_days")}},
    )
    return jsonify(ok=True, message=(
        f"Detection complete: {summary['idle']} idle, {summary['underutilized']} underutilized, "
        f"{summary['insufficient']} with insufficient data. "
        f"{summary['new_recommendations']} new recommendation(s), {summary['new_alerts']} new alert(s)."),
        summary=summary)


@idle_bp.route("/api/idle/thresholds", methods=["POST"])
@admin_required
def save_thresholds():
    """Persist thresholds for future runs (used by both Idle page and Alerts page)."""
    from flask import request

    result = settings_service.update_budget_and_thresholds(request.get_json(silent=True) or request.form)
    if result.get("error"):
        return jsonify(ok=False, error=result["error"]), 400
    audit_service.record_for_current_user("IDLE_THRESHOLDS_UPDATED",
                                          detail=settings_service.get_idle_thresholds())
    return jsonify(ok=True, message="Detection thresholds saved.")
