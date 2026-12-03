"""Report generation tests (CSV + PDF) and notification configuration."""
from app.models import AuditLog, NotificationDevice


def test_csv_report(db, admin_user, sample_data, app):
    from app.services import report_service

    filename, content = report_service.build_csv_report()
    assert filename.endswith(".csv")
    assert "Smart Cloud Cost" in content
    assert "RESOURCES" in content and "COST SUMMARY" in content
    assert len(content.splitlines()) > 10


def test_pdf_report(db, admin_user, sample_data, app):
    from app.services import report_service

    filename, path = report_service.build_pdf_report()
    assert filename.endswith(".pdf")
    with open(path, "rb") as fh:
        assert fh.read(5) == b"%PDF-"


def test_report_generation_is_audited(db, admin_user, sample_data, app):
    from app.services import report_service

    report_service.build_csv_report()
    entry = db.session.query(AuditLog).filter_by(action="REPORT_GENERATED") \
        .order_by(AuditLog.log_id.desc()).first()
    assert entry is not None


def test_reports_api_download(client, db, admin_user, sample_data):
    client.post("/login", data={"username": "pytest_admin", "password": "pytest-pass-123"})
    resp = client.get("/api/reports/csv")
    assert resp.status_code == 200
    assert "csv" in resp.mimetype
    resp = client.get("/api/reports/pdf")
    assert resp.status_code == 200
    assert resp.mimetype == "application/pdf"


def test_email_not_configured_is_honest(db, admin_user, sample_data, app):
    """Sending without a REAL reachable SMTP server must fail honestly,
    never pretend success."""
    from app.services import notification_service

    result = notification_service.send_test_email()
    assert result["ok"] is False
    assert result["message"], "a reason must always be reported"


def test_fcm_not_configured_is_honest(db, admin_user, sample_data, app):
    from app.services import notification_service

    result = notification_service.send_test_push()
    assert result["ok"] is False
    assert result["message"], "a reason must always be reported"


def test_device_registration(db, admin_user, sample_data, client):
    import uuid

    client.post("/login", data={"username": "pytest_admin", "password": "pytest-pass-123"})
    token = f"pytest-fcm-token-{uuid.uuid4().hex}"
    resp = client.post("/api/notifications/devices", json={
        "device_name": "pytest-phone", "platform": "android",
        "fcm_token": token})
    data = resp.get_json()
    assert resp.status_code == 200 and data["ok"]
    from app.models import NotificationDevice

    device = db.session.query(NotificationDevice).filter_by(device_name="pytest-phone").first()
    assert device is not None


def test_alert_status_updates(client, db, admin_user, sample_data):
    from app.models import ResourceAlert

    from app.utils import utcnow

    client.post("/login", data={"username": "pytest_admin", "password": "pytest-pass-123"})
    alert = ResourceAlert(
        account_id=sample_data["account_id"], resource_id=sample_data["resource_id"],
        alert_type="IDLE_RESOURCE", severity="MEDIUM",
        alert_title="pytest alert", alert_message="pytest", status="OPEN",
        detected_at=utcnow(),
    )
    db.session.add(alert)
    db.session.commit()
    resp = client.post(f"/api/alerts/{alert.alert_id}/status",
                       json={"status": "ACKNOWLEDGED"})
    data = resp.get_json()
    assert resp.status_code == 200 and data["ok"]
    assert db.session.get(ResourceAlert, alert.alert_id).status == "ACKNOWLEDGED"


def test_smtp_password_encrypted_at_rest(db, admin_user, sample_data, app):
    """Saving SMTP settings stores an encrypted password, never plaintext."""
    from app.services import settings_service

    from app.services.settings_service import get_smtp_password

    settings_service.update_email_settings({
        "email_enabled": True, "smtp_host": "smtp.test.local", "smtp_port": "587",
        "smtp_user": "tester", "smtp_password": "super-secret-42",
        "smtp_use_tls": True, "mail_from": "from@test.local", "mail_to": "to@test.local",
    })
    from app.models import NotificationSetting

    row = db.session.get(NotificationSetting, 1)
    assert row.smtp_password_encrypted is not None
    assert "super-secret-42" not in row.smtp_password_encrypted
    assert get_smtp_password() == "super-secret-42"  # decryptable round-trip
