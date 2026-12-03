"""Machine learning: usage prediction (Random Forest) pages + API."""
from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import select

from app.extensions import db
from app.models import CloudResource
from app.security import admin_required, login_required
from app.services import audit_service, ml_service

ml_bp = Blueprint("ml", __name__)


@ml_bp.route("/ml")
@login_required
def page():
    resources = db.session.scalars(
        select(CloudResource).where(CloudResource.resource_state != "TERMINATED")
        .order_by(CloudResource.resource_id)
    ).all()
    status = ml_service.get_model_status()
    return render_template(
        "ml_prediction.html",
        resources=[r.to_dict() for r in resources],
        status=status,
        min_samples_train=db_min("ML_MIN_TRAINING_SAMPLES"),
        min_samples_anomaly=db_min("ML_MIN_ANOMALY_SAMPLES"),
        horizon=db_min("ML_FORECAST_HORIZON_HOURS"),
    )


def db_min(key):
    from flask import current_app

    return current_app.config[key]


@ml_bp.route("/api/ml/train/<int:resource_id>", methods=["POST"])
@admin_required
def train(resource_id: int):
    from app.security import current_user

    result = ml_service.train_usage_model(resource_id, trained_by=current_user().username)
    audit_service.record_for_current_user(
        "ML_TRAIN", resource_type="EC2", resource_ref=str(resource_id),
        detail={k: v.get("status") for k, v in result.get("detail", {}).items()})
    if not result.get("ok"):
        return jsonify(ok=False, error="Training did not complete (insufficient data - see details).",
                       detail=result), 400
    return jsonify(ok=True, message="Model training complete.", result=result)


@ml_bp.route("/api/ml/train-all", methods=["POST"])
@admin_required
def train_all():
    """Train models for every RUNNING resource with enough data (max 10)."""
    from app.security import current_user

    resources = db.session.scalars(
        select(CloudResource).where(CloudResource.resource_state == "RUNNING")
        .limit(10)
    ).all()
    if not resources:
        return jsonify(ok=False, error="No RUNNING resources in the database. Sync AWS data first."), 400
    results = []
    for r in resources:
        results.append(ml_service.train_usage_model(r.resource_id, trained_by=current_user().username))
    ok_count = sum(1 for r in results if r.get("ok"))
    audit_service.record_for_current_user("ML_TRAIN_ALL", detail={
        "resources": len(results), "succeeded": ok_count})
    return jsonify(ok=True, message=f"Training finished: {ok_count}/{len(results)} resource(s) trained successfully.",
                   results=results)


@ml_bp.route("/api/ml/predict/<int:resource_id>", methods=["POST"])
@admin_required
def predict(resource_id: int):
    horizon = None
    data = request.get_json(silent=True) or {}
    if data.get("horizon_hours"):
        try:
            horizon = max(1, min(int(data["horizon_hours"]), 168))
        except (TypeError, ValueError):
            return jsonify(ok=False, error="horizon_hours must be an integer (1-168)."), 400
    result = ml_service.predict_usage(resource_id, horizon)
    audit_service.record_for_current_user("ML_PREDICT", resource_type="EC2",
                                          resource_ref=str(resource_id))
    if not result.get("ok"):
        return jsonify(ok=False, error="Prediction unavailable for this resource.",
                       detail=result), 400
    # attach right-sizing recommendation hint when both predictions exist
    resource = db.session.get(CloudResource, resource_id)
    cpu = result["predictions"].get("cpu", {})
    mem = result["predictions"].get("memory", {})
    if resource and cpu.get("status") == "SUCCESS":
        result["config_recommendation"] = ml_service.recommend_configuration(
            resource, cpu.get("predicted_avg", 0),
            mem.get("predicted_avg") if mem.get("status") == "SUCCESS" else None)
    return jsonify(ok=True, result=result)


@ml_bp.route("/api/ml/status")
@login_required
def status():
    return jsonify(ok=True, status=ml_service.get_model_status())
