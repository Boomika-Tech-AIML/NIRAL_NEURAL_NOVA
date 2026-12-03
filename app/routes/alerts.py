"""Alerts & notifications page: alert management, email/FCM config, budget."""
import sqlalchemy as sa
from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import select

from app.extensions import db
from app.models import NotificationDevice, ResourceAlert
from app.security import admin_required, login_required
from app.services import audit_service, notification_service, settings_service
from app.utils import sanitize_str, utcnow

alerts_bp = Blueprint("alerts", __name__)


@alerts_bp.route("/alerts")
@login_required
def page():
    severity = sanitize_str(request.args.get("severity"), 10)
    alert_type = sanitize_str(request.args.get("type"), 20)
    stmt = select(ResourceAlert).order_by(ResourceAlert.alert_id.desc()).limit(100)
    if severity and severity in ("INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"):
        stmt = stmt.where(ResourceAlert.severity == severity)
    if alert_type and alert_type in ("IDLE_RESOURCE", "USAGE_ANOMALY", "COST_THRESHOLD", "SYNC_ERROR", "OTHER"):
        stmt = stmt.where(ResourceAlert.alert_type == alert_type)
    alerts = db.session.scalars(stmt).all()
    devices = db.session.scalars(select(NotificationDevice).order_by(NotificationDevice.device_id)).all()
    open_total = db.session.scalar(
        select(sa.func.count(ResourceAlert.alert_id)).where(ResourceAlert.status == "OPEN")
    ) or 0

    return render_template(
        "alerts.html",
        alerts=[a.to_dict() for a in alerts],
        devices=[d.to_dict() for d in devices],
        settings=settings_service.get_effective_settings(),
        budget=settings_service.get_budget_monthly(),
        thresholds=settings_service.get_idle_thresholds(),
        email_configured=notification_service.email_configured(),
        fcm_configured=notification_service.fcm_configured(),
        filters={"severity": severity, "type": alert_type},
        open_total=open_total,
    )


@alerts_bp.route("/api/alerts/list")
@login_required
def list_json():
    alerts = db.session.scalars(
        select(ResourceAlert).order_by(ResourceAlert.alert_id.desc()).limit(200)
    ).all()
    return jsonify(ok=True, alerts=[a.to_dict() for a in alerts])


@alerts_bp.route("/api/alerts/<int:alert_id>/status", methods=["POST"])
@login_required
def update_status(alert_id: int):
    """Acknowledge / resolve / dismiss an alert."""
    from app.security import current_user

    data = request.get_json(silent=True) or request.form
    new_status = sanitize_str(data.get("status"), 15).upper()
    if new_status not in ("OPEN", "ACKNOWLEDGED", "RESOLVED", "DISMISSED"):
        return jsonify(ok=False, error="Invalid status."), 400
    alert = db.session.get(ResourceAlert, alert_id)
    if alert is None:
        return jsonify(ok=False, error="Alert not found."), 404
    alert.status = new_status
    alert.resolved_at = utcnow() if new_status in ("RESOLVED", "DISMISSED") else None
    audit_service.record_for_current_user(
        f"ALERT_{new_status}", resource_type="ALERT", resource_ref=str(alert_id))
    db.session.commit()
    return jsonify(ok=True, message=f"Alert #{alert_id} → {new_status}.", alert=alert.to_dict())


# ---------------------------------------------------------------------------
# Email notification configuration
# ---------------------------------------------------------------------------
@alerts_bp.route("/api/notifications/email", methods=["POST"])
@admin_required
def save_email_settings():
    data = request.get_json(silent=True) or request.form
    settings_service.update_email_settings(data)
    audit_service.record_for_current_user("EMAIL_SETTINGS_UPDATED")
    configured, why = notification_service.email_configured()
    return jsonify(ok=True, message="Email settings saved." + ("" if configured else f" Note: {why}"),
                   configured=configured)


@alerts_bp.route("/api/notifications/email/test", methods=["POST"])
@admin_required
def test_email():
    result = notification_service.send_test_email()
    audit_service.record_for_current_user("EMAIL_TEST", detail={"ok": result["ok"]})
    return jsonify(ok=result["ok"], message=result["message"])


# ---------------------------------------------------------------------------
# FCM (mobile push) configuration & devices
# ---------------------------------------------------------------------------
@alerts_bp.route("/api/notifications/fcm", methods=["POST"])
@admin_required
def save_fcm_settings():
    data = request.get_json(silent=True) or request.form
    settings_service.update_fcm_settings(data)
    audit_service.record_for_current_user("FCM_SETTINGS_UPDATED")
    configured, why = notification_service.fcm_configured()
    return jsonify(ok=True, message="FCM settings saved." + ("" if configured else f" Note: {why}"),
                   configured=configured)


@alerts_bp.route("/api/notifications/fcm/test", methods=["POST"])
@admin_required
def test_fcm():
    data = request.get_json(silent=True) or {}
    device_id = data.get("device_id")
    result = notification_service.send_test_push(device_id)
    audit_service.record_for_current_user("FCM_TEST", detail={"ok": result["ok"]})
    return jsonify(ok=result["ok"], message=result["message"])


@alerts_bp.route("/api/notifications/devices", methods=["POST"])
@login_required
def register_device():
    """Register a mobile device FCM token (any user may register their own device)."""
    from app.security import current_user

    data = request.get_json(silent=True) or request.form
    device_name = sanitize_str(data.get("device_name"), 100) or "My phone"
    platform = sanitize_str(data.get("platform"), 20).lower() or "android"
    token = sanitize_str(data.get("fcm_token"), 500)
    if not token:
        return jsonify(ok=False, error="FCM token is required."), 400
    if platform not in ("android", "ios", "web"):
        platform = "android"
    user = current_user()
    device = NotificationDevice(
        device_name=device_name,
        platform=platform,
        fcm_token=token,
        user_id=user.user_id if user else None,
        created_at=utcnow(),
    )
    db.session.add(device)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify(ok=False, error="This FCM token is already registered."), 400
    audit_service.record_for_current_user("DEVICE_REGISTERED", resource_type="DEVICE",
                                          resource_ref=str(device.device_id),
                                          detail={"device_name": device_name})
    return jsonify(ok=True, message=f"Device '{device_name}' registered.", device=device.to_dict())


@alerts_bp.route("/api/notifications/devices/<int:device_id>/delete", methods=["POST"])
@admin_required
def delete_device(device_id: int):
    device = db.session.get(NotificationDevice, device_id)
    if device is None:
        return jsonify(ok=False, error="Device not found."), 404
    name = device.device_name
    db.session.delete(device)
    db.session.commit()
    audit_service.record_for_current_user("DEVICE_DELETED", resource_type="DEVICE",
                                          resource_ref=str(device_id), detail={"device_name": name})
    return jsonify(ok=True, message=f"Device '{name}' removed.")


@alerts_bp.route("/api/notifications/devices/<int:device_id>/toggle", methods=["POST"])
@admin_required
def toggle_device(device_id: int):
    device = db.session.get(NotificationDevice, device_id)
    if device is None:
        return jsonify(ok=False, error="Device not found."), 404
    device.is_active = not device.is_active
    db.session.commit()
    return jsonify(ok=True, message=f"Device '{device.device_name}' {'enabled' if device.is_active else 'disabled'}.",
                   device=device.to_dict())
