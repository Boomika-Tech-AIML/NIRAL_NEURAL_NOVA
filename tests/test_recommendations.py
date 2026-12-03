"""Recommendation approval workflow + EC2 action safety tests."""
from app.models import CloudResource, Recommendation

from app.utils import utcnow


def _rec(db, sample_data, status="NEW", rtype="REVIEW_IDLE", rid=None):
    rec = Recommendation(
        account_id=sample_data["account_id"], resource_id=rid or sample_data["resource_id"],
        recommendation_type=rtype, title=f"pytest rec {rtype}",
        description="pytest-created", estimated_monthly_saving=9.99,
        currency="USD", status=status, requires_human_approval=True,
    )
    db.session.add(rec)
    db.session.commit()
    return rec


def _login(client):
    client.post("/login", data={"username": "pytest_admin", "password": "pytest-pass-123"})


def _clear_approvals(db, resource_id):
    """Remove stale APPROVED recommendations from earlier runs (tests share
    one MySQL database and don't roll back)."""
    db.session.query(Recommendation).filter(
        Recommendation.resource_id == resource_id,
        Recommendation.status == "APPROVED",
    ).delete()
    db.session.commit()


def test_approval_via_api(client, db, admin_user, sample_data):
    _login(client)
    rec = _rec(db, sample_data)
    resp = client.post(f"/api/recommendations/{rec.recommendation_id}/approve")
    data = resp.get_json()
    assert resp.status_code == 200 and data["ok"]
    assert db.session.get(Recommendation, rec.recommendation_id).status == "APPROVED"


def test_rejection_via_api(client, db, admin_user, sample_data):
    _login(client)
    rec = _rec(db, sample_data)
    resp = client.post(f"/api/recommendations/{rec.recommendation_id}/reject")
    assert resp.status_code == 200
    assert db.session.get(Recommendation, rec.recommendation_id).status == "REJECTED"


def test_viewer_cannot_approve(client, db, admin_user, sample_data):
    client.post("/login", data={"username": "pytest_viewer", "password": "pytest-pass-123"})
    rec = _rec(db, sample_data)
    resp = client.post(f"/api/recommendations/{rec.recommendation_id}/approve")
    assert resp.status_code == 403
    assert db.session.get(Recommendation, rec.recommendation_id).status == "NEW"


def test_stop_requires_approved_recommendation(client, db, admin_user, sample_data):
    """EC2 stop must be refused without an APPROVED recommendation, even for admin."""
    _login(client)
    _clear_approvals(db, sample_data["resource_id"])
    resp = client.post(f"/api/ec2/{sample_data['resource_id']}/stop",
                       json={"confirm_resource_id": sample_data["resource_id"]})
    data = resp.get_json()
    assert resp.status_code == 400
    assert "APPROVED" in data["error"]


def test_stop_requires_matching_confirmation(client, db, admin_user, sample_data):
    """confirm_resource_id must match the target (two-step confirmation)."""
    _login(client)
    rec = _rec(db, sample_data, status="APPROVED")
    resp = client.post(f"/api/ec2/{sample_data['resource_id']}/stop",
                       json={"confirm_resource_id": 999999})
    data = resp.get_json()
    assert resp.status_code == 400
    assert "does not match" in data["error"]


def test_stop_without_credentials_fails_gracefully(client, db, admin_user, sample_data):
    """With approval + confirmation but no AWS credentials, the action fails
    with a clear configuration error (no resource is modified)."""
    _login(client)
    rec = _rec(db, sample_data, status="APPROVED")
    resp = client.post(f"/api/ec2/{sample_data['resource_id']}/stop",
                       json={"confirm_resource_id": sample_data["resource_id"]})
    data = resp.get_json()
    assert resp.status_code == 400
    assert data["ok"] is False
    assert ("AWS" in data["error"] or "credentials" in data["error"].lower())
    assert db.session.get(Recommendation, rec.recommendation_id).status == "APPROVED"


def test_start_blocked_for_running_instance(client, db, admin_user, sample_data):
    _login(client)
    resp = client.post(f"/api/ec2/{sample_data['resource_id']}/start",
                       json={"confirm_resource_id": sample_data["resource_id"]})
    data = resp.get_json()
    assert resp.status_code == 400
    assert "only STOPPED" in data["error"]


def test_approval_flow_updates_reviewed_at(client, db, admin_user, sample_data):
    _login(client)
    rec = _rec(db, sample_data)
    assert rec.reviewed_at is None
    client.post(f"/api/recommendations/{rec.recommendation_id}/approve")
    assert db.session.get(Recommendation, rec.recommendation_id).reviewed_at is not None


def test_audit_log_records_admin_actions(client, db, admin_user, sample_data):
    from app.models import AuditLog

    _login(client)
    rec = _rec(db, sample_data)
    client.post(f"/api/recommendations/{rec.recommendation_id}/approve")
    entry = db.session.query(AuditLog).filter_by(
        action="RECOMMENDATION_APPROVED").order_by(AuditLog.log_id.desc()).first()
    assert entry is not None
    assert entry.username == "pytest_admin"
    assert str(rec.recommendation_id) in (entry.detail or "")
