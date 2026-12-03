"""Pytest fixtures. Tests run against the real MySQL `cloud_guardian` database
when available (default), falling back to SQLite in-memory when MySQL is not
reachable (e.g. CI without MySQL).

The MySQL connection details come from .env / environment (same as the app).
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import TestingConfig  # noqa: E402


def _mysql_available() -> bool:
    try:
        import pymysql

        from config import BaseConfig

        conn = pymysql.connect(
            host=BaseConfig.DB_HOST, port=BaseConfig.DB_PORT,
            user=BaseConfig.DB_USER, password=BaseConfig.DB_PASSWORD,
            database=BaseConfig.DB_NAME, connect_timeout=3,
        )
        conn.close()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session", autouse=True)
def cleanup_pytest_artifacts(app):
    """The shared MySQL database does not roll back between tests/runs.
    Before each session, purge rows created by previous pytest runs."""
    from sqlalchemy import text

    with app.app_context():
        db_ = app.extensions["sqlalchemy"]
        db_.session.execute(text(
            "DELETE rm FROM resource_metrics rm JOIN cloud_resources cr "
            "ON cr.resource_id = rm.resource_id WHERE cr.cloud_resource_id LIKE 'i-pytest-%'"))
        db_.session.execute(text(
            "DELETE cr FROM cloud_resources cr WHERE cr.cloud_resource_id LIKE 'i-pytest-%'"))
        db_.session.execute(text("DELETE FROM aws_accounts WHERE account_name LIKE 'pytest-%'"))
        db_.session.execute(text("DELETE FROM aws_accounts WHERE aws_account_number LIKE '22%'"))
        db_.session.execute(text("DELETE FROM users WHERE username LIKE 'pytest_%'"))
        db_.session.execute(text("DELETE FROM notification_devices WHERE fcm_token LIKE 'pytest-%'"))
        db_.session.execute(text(
            "DELETE r FROM recommendations r JOIN cloud_resources cr ON cr.resource_id = r.resource_id "
            "WHERE cr.cloud_resource_id LIKE 'i-pytest-%'"))
        db_.session.execute(text(
            "DELETE a FROM resource_alerts a JOIN cloud_resources cr ON cr.resource_id = a.resource_id "
            "WHERE cr.cloud_resource_id LIKE 'i-pytest-%'"))
        db_.session.execute(text("DELETE FROM model_training_history WHERE trained_by = 'pytest'"))
        db_.session.execute(text(
            "DELETE p FROM ml_predictions p JOIN cloud_resources cr ON cr.resource_id = p.resource_id "
            "WHERE cr.cloud_resource_id LIKE 'i-pytest-%'"))
        db_.session.execute(text(
            "DELETE FROM audit_logs WHERE username LIKE 'pytest_%' OR username = 'bootstrap_admin'"))
        db_.session.commit()
    yield


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    """Create the Flask app in TESTING mode with migrations applied."""
    use_mysql = os.environ.get("TEST_DB", "mysql") == "mysql" and _mysql_available()

    class TestConfig(TestingConfig):
        SECRET_KEY = "test-secret-key-for-pytest-only"
        if use_mysql:
            pass  # use the configured MySQL URI (cloud_guardian)
        else:
            SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path_factory.mktemp('db')}/test_guardian.db"
        TESTING = True
        WTF_CSRF_ENABLED = False
        ML_MODEL_DIR = str(tmp_path_factory.mktemp("models"))
        REPORT_OUTPUT_DIR = str(tmp_path_factory.mktemp("reports"))

    from app import create_app

    application = create_app(TestConfig)
    with application.app_context():
        # apply additional-table migrations (idempotent)
        from database.migrate import apply_migrations

        applied = apply_migrations()
        yield application
        db = application.extensions["sqlalchemy"]
        db.session.remove()
    print(f"\n[fixtures] migrations applied this run: {applied} (mysql={use_mysql})")


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def db(app):
    with app.app_context():
        yield app.extensions["sqlalchemy"]


@pytest.fixture()
def admin_user(db):
    from app.models import User

    from app.utils import utcnow

    user = db.session.query(User).filter_by(username="pytest_admin").first()
    if user is None:
        user = User(username="pytest_admin", email="pytest_admin@example.com",
                    role="ADMIN", is_active=True, created_at=utcnow())
        user.set_password("pytest-pass-123")
        db.session.add(user)
    else:
        user.role = "ADMIN"
        user.is_active = True
    viewer = db.session.query(User).filter_by(username="pytest_viewer").first()
    if viewer is None:
        viewer = User(username="pytest_viewer", email="pytest_viewer@example.com",
                      role="VIEWER", is_active=True, created_at=utcnow())
        viewer.set_password("pytest-pass-123")
        db.session.add(viewer)
    db.session.commit()
    return {"admin": user, "viewer": viewer}


@pytest.fixture()
def sample_data(db, admin_user):
    """Insert (only once) a small SAMPLE dataset + return ids."""
    from datetime import timedelta

    from app.models import AwsAccount, CloudResource, CostRecord, ResourceMetric

    from app.utils import utcnow

    account = db.session.query(AwsAccount).filter_by(aws_account_number="111111111111").first()
    if account is None:
        account = AwsAccount(account_name="pytest-sample", aws_account_number="111111111111",
                             default_region="us-east-1", connection_status="PENDING")
        db.session.add(account)
        db.session.flush()

    resource = db.session.query(CloudResource).filter_by(cloud_resource_id="i-pytest-idle").first()
    if resource is None:
        resource = CloudResource(
            account_id=account.account_id, provider="AWS", resource_type="EC2",
            cloud_resource_id="i-pytest-idle", resource_name="[pytest] idle-instance",
            region="us-east-1", instance_type="t3.micro", operating_system="Linux",
            resource_state="RUNNING", vcpu_count=1, memory_gb=1.0,
        )
        db.session.add(resource)
        db.session.flush()
        now = utcnow().replace(minute=0, second=0, microsecond=0)
        metrics = []
        for i in range(120):  # 5 days of hourly idle metrics
            metrics.append(ResourceMetric(
                resource_id=resource.resource_id,
                metric_time=now - timedelta(hours=i),
                cpu_utilization_pct=2.0 + (i % 5) * 0.4,
                memory_utilization_pct=6.0 + (i % 7) * 0.3,
                network_in_bytes=1_000_000 + i * 100,
                network_out_bytes=900_000 + i * 100,
                data_source="AWS_CLOUDWATCH",
                created_at=utcnow(),
            ))
        db.session.add_all(metrics)
        today = utcnow().date()
        for i in range(20):
            db.session.add(CostRecord(
                account_id=account.account_id, resource_id=None,
                billing_date=today - timedelta(days=i),
                service_name="Amazon Elastic Compute Cloud",
                amount=3.0 + i * 0.01, currency="USD",
                data_source="AWS_COST_EXPLORER", created_at=utcnow(),
            ))
    db.session.commit()
    return {"account_id": account.account_id, "resource_id": resource.resource_id}
