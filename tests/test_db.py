"""Database connectivity + migration tests."""
from sqlalchemy import inspect, text


def test_mysql_connection(db):
    """SELECT 1 must work against the configured database."""
    assert db.session.execute(text("SELECT 1")).scalar() == 1


def test_existing_schema_tables_present(db):
    """The 7 tables from cloud_guardian_mysql_setup.sql must exist."""
    names = set(inspect(db.engine).get_table_names())
    for table in ("aws_accounts", "cloud_resources", "resource_metrics",
                  "cost_records", "ml_predictions", "recommendations", "resource_alerts"):
        assert table in names, f"missing existing table: {table}"


def test_additional_tables_created_by_migration(db):
    names = set(inspect(db.engine).get_table_names())
    for table in ("users", "audit_logs", "notification_settings",
                  "notification_devices", "app_settings", "model_training_history"):
        assert table in names, f"missing migrated table: {table}"


def test_views_exist_on_mysql(db):
    """The two views from the original setup script (MySQL only)."""
    if db.engine.dialect.name != "mysql":
        import pytest

        pytest.skip("views checked only on MySQL")
    names = set(inspect(db.engine).get_view_names())
    assert "v_cloud_resources" in names
    assert "v_daily_service_costs" in names


def test_existing_tables_untouched_columns(db):
    """Spot-check that existing tables kept their original columns."""
    cols = {c["name"] for c in inspect(db.engine).get_columns("cloud_resources")}
    for expected in ("resource_id", "account_id", "cloud_resource_id", "region",
                     "instance_type", "resource_state", "vcpu_count", "memory_gb"):
        assert expected in cols


def test_notification_settings_singleton(db):
    from app.models import NotificationSetting

    row = db.session.get(NotificationSetting, 1)
    assert row is not None
    assert row.email_enabled in (True, False)


def test_app_setting_roundtrip(db):
    from app.models import AppSetting

    AppSetting.set("pytest_key", "pytest_value")
    db.session.commit()
    assert AppSetting.get("pytest_key") == "pytest_value"
