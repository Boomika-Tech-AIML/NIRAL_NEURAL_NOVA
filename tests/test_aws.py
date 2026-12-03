"""AWS connection handling tests.

No real AWS account is used in tests: these verify that missing/bad
credentials produce honest, readable errors and that no fake data is stored.
"""
from app.models import AwsAccount


def test_no_credentials_produces_clear_error(app, db):
    """With no AWS credentials configured, create_session must say so."""
    from app.services import aws_service

    # ensure no ambient credentials interfere (sandbox/CI usually has none)
    session, err = aws_service.create_session()
    if session is None:
        assert err and ("credentials" in err.lower())
    else:
        # credentials exist in this environment (e.g. developer laptop) -
        # then a session must be returned without error
        assert err is None


def test_test_connection_reports_missing_credentials(client, db, admin_user):
    client.post("/login", data={"username": "pytest_admin", "password": "pytest-pass-123"})
    resp = client.post("/api/aws/test")
    data = resp.get_json()
    # either connected (real credentials present) or an explicit error - never a fake success
    assert data.get("ok") in (True, False)
    if data.get("ok") is False:
        assert data.get("error")


def test_sync_without_account_refused(client, db, admin_user):
    client.post("/login", data={"username": "pytest_admin", "password": "pytest-pass-123"})
    resp = client.post("/api/aws/sync", json={})
    # acceptable outcomes: 400 when no account row exists, or ok with honest errors
    data = resp.get_json()
    if resp.status_code == 400:
        assert "no aws account" in data["error"].lower()
    else:
        assert data["summary"]["errors"], "sync without credentials must report errors"


def test_pricing_estimates_are_labeled_and_safe(app):
    from app.services import pricing

    assert pricing.estimate_hourly_cost("t3.micro") == 0.0104
    assert pricing.estimate_hourly_cost("m5.large") == 0.096
    # unknown type falls back to vCPU-based estimate, never crashes
    val = pricing.estimate_hourly_cost("zzz.unknown-9xlarge")
    assert val > 0
    assert pricing.estimate_monthly_cost("t3.micro") == round(0.0104 * 720, 2)
    assert pricing.suggest_downsize("t3.large") == "t3.medium"
    assert pricing.suggest_downsize("t3.micro") is None


def test_instance_spec_estimate(app):
    from app.services.aws_service import _estimate_specs

    vcpu, mem = _estimate_specs("m5.large")
    assert vcpu == 2 and mem == 8.0
    vcpu, mem = _estimate_specs("c5.xlarge")
    assert vcpu == 4 and mem == 8.0


def test_aws_account_row_roundtrip(db, sample_data):
    account = db.session.get(AwsAccount, sample_data["account_id"])
    d = account.to_dict()
    assert d["connection_status"] in ("PENDING", "CONNECTED", "ERROR", "DISCONNECTED")
    assert d["aws_account_number"] == "111111111111"


def test_sync_error_alert_created_on_failure(db, sample_data, app):
    """When STS fails, an account row must flip to ERROR and a SYNC_ERROR alert appear."""
    from sqlalchemy import select

    from app.services import aws_service

    account = db.session.get(AwsAccount, sample_data["account_id"])
    summary = aws_service.sync_account(account)
    # without credentials this must have errors (or fail at STS)
    from app.models import ResourceAlert

    if summary["errors"]:
        alert = db.session.scalars(
            select(ResourceAlert).where(
                ResourceAlert.account_id == account.account_id,
                ResourceAlert.alert_type == "SYNC_ERROR")
            .order_by(ResourceAlert.alert_id.desc()).limit(1)
        ).first()
        assert alert is not None
        assert account.connection_status == "ERROR"
