"""Anomaly detection page (IsolationForest): usage + spend anomalies."""
from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import select

from app.extensions import db
from app.models import CloudResource, MlPrediction
from app.security import admin_required, login_required
from app.services import audit_service, ml_service

anomaly_bp = Blueprint("anomaly", __name__)


@anomaly_bp.route("/anomaly")
@login_required
def page():
    resources = db.session.scalars(
        select(CloudResource).where(CloudResource.resource_state != "TERMINATED")
        .order_by(CloudResource.resource_id)
    ).all()
    predictions = db.session.scalars(
        select(MlPrediction).where(MlPrediction.prediction_type == "ANOMALY")
        .order_by(MlPrediction.prediction_id.desc()).limit(20)
    ).all()
    return render_template(
        "anomaly.html",
        resources=[r.to_dict() for r in resources],
        predictions=[p.to_dict() for p in predictions],
        min_samples=db_min(),
    )


def db_min() -> int:
    from flask import current_app

    return current_app.config["ML_MIN_ANOMALY_SAMPLES"]


@anomaly_bp.route("/api/anomaly/run/<int:resource_id>", methods=["POST"])
@admin_required
def run(resource_id: int):
    from app.security import current_user

    result = ml_service.detect_resource_anomalies(resource_id, trained_by=current_user().username)
    audit_service.record_for_current_user("ANOMALY_RUN", resource_type="EC2",
                                          resource_ref=str(resource_id),
                                          detail={"ok": result.get("ok"),
                                                  "anomalies": len(result.get("anomalous_points", []))})
    if not result.get("ok"):
        return jsonify(ok=False, error=result.get("message", "Anomaly detection failed."), detail=result), 400
    return jsonify(ok=True, message=(
        f"IsolationForest analysed {result['samples']} datapoints; "
        f"{len(result['anomalous_points'])} anomalous point(s) flagged "
        f"({result['anomaly_rate']:.1%} rate)."), result=result)


@anomaly_bp.route("/api/anomaly/spend", methods=["POST"])
@admin_required
def spend():
    from app.security import current_user

    data = request.get_json(silent=True) or {}
    account_id = data.get("account_id")
    result = ml_service.detect_spend_anomalies(account_id, trained_by=current_user().username)
    audit_service.record_for_current_user("ANOMALY_SPEND_RUN", detail={
        "ok": result.get("ok"), "status": result.get("status")})
    if not result.get("ok"):
        return jsonify(ok=False, error=result.get("message", "Spend anomaly detection failed."), detail=result), 400
    return jsonify(ok=True, message=(
        f"Spend anomaly scan complete over {result['days']} days of billing history; "
        f"{len(result['anomaly_days'])} anomalous day(s) flagged."), result=result)


@anomaly_bp.route("/api/anomaly/predictions")
@login_required
def predictions():
    preds = db.session.scalars(
        select(MlPrediction).where(MlPrediction.prediction_type == "ANOMALY")
        .order_by(MlPrediction.prediction_id.desc()).limit(50)
    ).all()
    return jsonify(ok=True, predictions=[p.to_dict() for p in preds])
