"""Flask routes: pages render, APIs respond, auth + RBAC enforced."""
from app.models import User

from app.utils import utcnow


def _login(client, username, password):
    page = client.get("/login")
    assert page.status_code == 200
    resp = client.post("/login", data={"username": username, "password": password},
                       follow_redirects=True)
    return resp


def test_first_run_redirects_to_register(client, db):
    """With zero users the login page redirects to registration bootstrap."""
    client.get("/logout")
    resp = client.get("/login")
    # when no users exist at all, /login redirects to /register
    if db.session.query(User.user_id).count() == 0:
        assert resp.status_code == 302
        assert "/register" in resp.headers["Location"]
    else:
        assert resp.status_code == 200


def test_register_first_admin(client, db):
    """Registration creates the first ADMIN user when the table is empty."""
    if db.session.query(User.user_id).count() > 0:
        # bootstrap already happened in another test; registration must be refused
        resp = client.post("/register", data={
            "username": "late_admin", "email": "late@example.com",
            "password": "password-123", "confirm_password": "password-123",
        })
        assert resp.status_code == 400
        return
    resp = client.post("/register", data={
        "username": "bootstrap_admin", "email": "admin@example.com",
        "password": "bootstrap-pass-1", "confirm_password": "bootstrap-pass-1",
    }, follow_redirects=True)
    assert resp.status_code == 200
    user = db.session.query(User).filter_by(username="bootstrap_admin").first()
    assert user is not None and user.role == "ADMIN"


def test_protected_pages_redirect_anonymous(client):
    for path in ("/", "/resources", "/idle", "/ml", "/anomaly", "/cost",
                 "/forecast", "/recommendations", "/alerts", "/reports",
                 "/history", "/admin", "/aws"):
        resp = client.get(path)
        assert resp.status_code in (301, 302), f"{path} should redirect anonymous users"


def test_api_requires_auth(client):
    resp = client.get("/api/alerts/list")
    assert resp.status_code == 401
    resp = client.get("/api/admin/status")
    assert resp.status_code == 401


def test_login_admin(client, admin_user):
    resp = _login(client, "pytest_admin", "pytest-pass-123")
    assert resp.status_code == 200


def test_wrong_password_rejected(client, admin_user):
    resp = client.post("/login", data={"username": "pytest_admin", "password": "nope-nope"})
    assert resp.status_code == 401


def test_dashboard_renders(client, admin_user, sample_data):
    _login(client, "pytest_admin", "pytest-pass-123")
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Dashboard" in resp.data


def test_dashboard_charts_api(client, admin_user, sample_data):
    _login(client, "pytest_admin", "pytest-pass-123")
    resp = client.get("/api/dashboard/charts")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert "daily_costs" in data and "services" in data and "utilization" in data


def test_viewer_cannot_access_admin_panel(client, admin_user):
    _login(client, "pytest_viewer", "pytest-pass-123")
    resp = client.get("/admin")
    assert resp.status_code == 403
    resp = client.get("/api/admin/status")
    assert resp.status_code == 403


def test_resources_list_and_filters(client, admin_user, sample_data):
    _login(client, "pytest_admin", "pytest-pass-123")
    resp = client.get("/resources")
    assert resp.status_code == 200
    resp = client.get("/resources?q=pytest&state=RUNNING")
    assert resp.status_code == 200
    assert b"pytest" in resp.data.lower()
    resp = client.get("/api/resources/list?region=us-east-1")
    data = resp.get_json()
    assert data["ok"] and data["count"] >= 1


def test_resource_detail_and_metrics(client, admin_user, sample_data):
    _login(client, "pytest_admin", "pytest-pass-123")
    resp = client.get(f"/resources/{sample_data['resource_id']}")
    assert resp.status_code == 200
    resp = client.get(f"/api/resources/{sample_data['resource_id']}/metrics?hours=168")
    data = resp.get_json()
    assert data["ok"]
    assert data["stats"]["datapoints"] >= 100
    assert data["stats"]["has_memory_metrics"] is True


def test_health_endpoint(client):
    resp = client.get("/health")
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["ok"] is True


def test_logout(client, admin_user):
    _login(client, "pytest_admin", "pytest-pass-123")
    resp = client.get("/logout")
    assert resp.status_code in (301, 302)
    resp = client.get("/")
    assert resp.status_code in (301, 302)  # protected again
