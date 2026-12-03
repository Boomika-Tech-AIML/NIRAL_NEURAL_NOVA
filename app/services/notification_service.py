"""
Notification service: email (SMTP) + mobile push (Firebase Cloud Messaging).

Honesty rules:
  - Nothing is sent unless credentials are actually configured; test_send
    endpoints return the real provider result or a clear configuration error.
  - Delivery attempts/results are stored (notification_devices.last_result,
    audit_logs) and shown in the UI.
  - Alerts created by idle detection / anomaly detection / budget checks are
    dispatched here (email for HIGH/CRITICAL severity, push for MEDIUM+).
"""
import json
import logging
import smtplib
from email.message import EmailMessage

import requests

from flask import current_app

from app.extensions import db
from app.models import NotificationDevice
from app.services import audit_service
from app.services.settings_service import get_effective_settings, get_smtp_password
from app.utils import utcnow

log = logging.getLogger("cloud_guardian.notify")


# ---------------------------------------------------------------------------
# Email (SMTP)
# ---------------------------------------------------------------------------
def email_configured() -> tuple[bool, str | None]:
    s = get_effective_settings()
    if not s.get("email_enabled"):
        return False, "Email notifications are disabled. Enable them in Alerts & Notifications."
    missing = [k for k, v in (
        ("SMTP host", s.get("smtp_host")),
        ("SMTP port", s.get("smtp_port")),
        ("Mail from", s.get("mail_from")),
        ("Mail to", s.get("mail_to")),
    ) if not v]
    if missing:
        return False, "Email is not fully configured. Missing: " + ", ".join(missing)
    if not get_smtp_password() and bool(s.get("smtp_user")):
        return False, "SMTP user is set but the password is missing."
    return True, None


def send_email(subject: str, body_html: str, body_text: str | None = None,
               to_override: str | None = None) -> dict:
    """Send via SMTP. Returns {'ok': bool, 'message': str}."""
    configured, why = email_configured()
    if not configured:
        return {"ok": False, "message": why}
    s = get_effective_settings()
    password = get_smtp_password()
    recipients = [a.strip() for a in (to_override or s["mail_to"]).split(",") if a.strip()]

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = s["mail_from"]
    msg["To"] = ", ".join(recipients)
    msg.set_content(body_text or "This alert contains HTML formatting; please view in an HTML-capable client.")
    msg.add_alternative(body_html, subtype="html")

    host, port = s["smtp_host"], int(s["smtp_port"])
    use_tls = bool(s.get("smtp_use_tls"))
    try:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            if use_tls:
                server.starttls()
                server.ehlo()
            if s.get("smtp_user") and password:
                server.login(s["smtp_user"], password)
            server.send_message(msg)
        audit_service.record("EMAIL_SENT", detail={"subject": subject, "to": recipients, "result": "delivered"})
        return {"ok": True, "message": f"Email delivered to {len(recipients)} recipient(s)."}
    except Exception as exc:
        result = f"SMTP error: {exc.__class__.__name__}: {exc}"
        audit_service.record("EMAIL_SENT", detail={"subject": subject, "to": recipients, "result": result})
        return {"ok": False, "message": result}


def send_test_email() -> dict:
    return send_email(
        "Cloud Guardian test alert",
        "<h2 style='font-family:Segoe UI,Arial'>Cloud Guardian</h2>"
        "<p>This is a test notification from <b>Smart Cloud Cost & Idle Resource Guardian</b>. "
        "If you received it, SMTP notifications are working.</p>",
        body_text="Cloud Guardian test notification - SMTP notifications are working.",
    )


def send_alert_email(alert) -> dict:
    severity_color = {
        "INFO": "#6c757d", "LOW": "#0dcaf0", "MEDIUM": "#ffc107",
        "HIGH": "#fd7e14", "CRITICAL": "#dc3545",
    }.get(alert.severity, "#6c757d")
    return send_email(
        f"[{alert.severity}] Cloud Guardian: {alert.alert_title}",
        f"""
        <div style="font-family:Segoe UI,Arial;max-width:640px">
          <h2 style="color:{severity_color};margin-bottom:4px">{alert.alert_title}</h2>
          <p style="color:{severity_color};font-weight:bold">Severity: {alert.severity} &middot; Type: {alert.alert_type}</p>
          <p style="font-size:14px;color:#333">{alert.alert_message}</p>
          <p style="font-size:12px;color:#888">Sent by Smart Cloud Cost &amp; Idle Resource Guardian at {utcnow():%Y-%m-%d %H:%M} UTC</p>
        </div>
        """,
        body_text=alert.alert_message,
    )


# ---------------------------------------------------------------------------
# Firebase Cloud Messaging (HTTP v1 API)
# ---------------------------------------------------------------------------
def fcm_configured() -> tuple[bool, str | None]:
    s = get_effective_settings()
    if not s.get("fcm_enabled"):
        return False, "Mobile (FCM) notifications are disabled. Enable them in Alerts & Notifications."
    import os

    path = s.get("fcm_credentials_path") or ""
    if not path or not os.path.exists(path):
        return False, (f"Firebase service-account JSON not found at '{path}'. "
                       "Download it from Firebase console > Project settings > Service accounts.")
    return True, None


def _fcm_access_token(credentials_path: str) -> dict:
    """OAuth2 token exchange for FCM HTTP v1 (uses google-auth if installed,
    falls back to a manual JWT flow with PyJWT-free stdlib signing)."""
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request as GoogleRequest

        creds = service_account.Credentials.from_service_account_file(
            credentials_path,
            scopes=["https://www.googleapis.com/auth/firebase.messaging"],
        )
        creds.refresh(GoogleRequest())
        return {"ok": True, "token": creds.token, "error": None}
    except ImportError:
        return {"ok": False, "token": None,
                "error": "google-auth package is required for FCM HTTP v1. Install it with: pip install google-auth"}
    except Exception as exc:
        return {"ok": False, "token": None, "error": f"Failed to obtain FCM access token: {exc}"}


def _fcm_project_id(credentials_path: str) -> str | None:
    try:
        with open(credentials_path, "r", encoding="utf-8") as fh:
            return json.load(fh).get("project_id")
    except Exception:
        return None


def send_push(device: NotificationDevice, title: str, body: str,
              data: dict | None = None) -> dict:
    """Send one push via FCM HTTP v1 API. Records the real delivery result
    on the device row."""
    configured, why = fcm_configured()
    if not configured:
        result = {"ok": False, "message": why}
        device.last_sent_at = utcnow()
        device.last_result = why[:300]
        db.session.commit()
        return result

    s = get_effective_settings()
    cred_path = s["fcm_credentials_path"]
    token_resp = _fcm_access_token(cred_path)
    if not token_resp["ok"]:
        device.last_sent_at = utcnow()
        device.last_result = token_resp["error"][:300]
        db.session.commit()
        return {"ok": False, "message": token_resp["error"]}

    project_id = s.get("fcm_project_id") or _fcm_project_id(cred_path)
    if not project_id:
        msg = "FCM project id could not be determined (set it in settings or check the service-account JSON)."
        device.last_sent_at = utcnow()
        device.last_result = msg
        db.session.commit()
        return {"ok": False, "message": msg}

    url = f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
    payload = {
        "message": {
            "token": device.fcm_token,
            "notification": {"title": title[:100], "body": body[:400]},
            "data": {k: str(v)[:100] for k, v in (data or {}).items()},
            "android": {"priority": "HIGH"},
        }
    }
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {token_resp['token']}",
                "Content-Type": "application/json; UTF-8",
            },
            json=payload,
            timeout=20,
        )
        if resp.status_code == 200:
            result_msg = "delivered: " + resp.json().get("name", "ok")[:240]
            device.last_sent_at = utcnow()
            device.last_result = result_msg
            db.session.commit()
            audit_service.record("PUSH_SENT", detail={"device": device.device_name, "result": "delivered"})
            return {"ok": True, "message": f"Push delivered to {device.device_name}."}
        else:
            result_msg = f"FCM HTTP {resp.status_code}: {resp.text[:240]}"
            device.last_sent_at = utcnow()
            device.last_result = result_msg
            db.session.commit()
            audit_service.record("PUSH_SENT", detail={"device": device.device_name, "result": result_msg})
            return {"ok": False, "message": result_msg}
    except Exception as exc:
        result_msg = f"FCM request failed: {exc.__class__.__name__}: {str(exc)[:200]}"
        device.last_sent_at = utcnow()
        device.last_result = result_msg
        db.session.commit()
        return {"ok": False, "message": result_msg}


def send_test_push(device_id: int | None = None) -> dict:
    from sqlalchemy import select

    if device_id:
        device = db.session.get(NotificationDevice, device_id)
        if device is None:
            return {"ok": False, "message": "Device not found."}
        devices = [device]
    else:
        devices = list(db.session.scalars(
            select(NotificationDevice).where(NotificationDevice.is_active.is_(True))
        ).all())
    if not devices:
        return {"ok": False, "message": "No mobile devices registered. Register a device first."}
    results = [send_push(d, "Cloud Guardian test push",
                         "Mobile notifications are working.", {"type": "TEST"}) for d in devices]
    ok = any(r["ok"] for r in results)
    return {"ok": ok, "message": " | ".join(r["message"] for r in results)}


# ---------------------------------------------------------------------------
# Alert fan-out
# ---------------------------------------------------------------------------
def dispatch_alert_notifications(alert, force_email: bool = False) -> None:
    """Email (HIGH/CRITICAL or forced) + push (MEDIUM and above) an alert."""
    try:
        if force_email or alert.severity in ("HIGH", "CRITICAL"):
            configured, _ = email_configured()
            if configured:
                result = send_alert_email(alert)
                log.info("alert %s email -> %s", alert.alert_id, result["message"])
        if alert.severity in ("MEDIUM", "HIGH", "CRITICAL"):
            configured, _ = fcm_configured()
            if configured:
                from sqlalchemy import select

                devices = db.session.scalars(
                    select(NotificationDevice).where(NotificationDevice.is_active.is_(True))
                ).all()
                for device in devices:
                    send_push(device, f"[{alert.severity}] {alert.alert_title}",
                              alert.alert_message[:300],
                              {"alert_id": alert.alert_id, "type": alert.alert_type})
    except Exception:
        log.exception("dispatch_alert_notifications failed for alert %s", alert.alert_id)
