"""
Application factory for Smart Cloud Cost & Idle Resource Guardian.

Creates the Flask app, initialises extensions, registers blueprints,
error handlers, template filters and the CLI command
(`flask init-app` applies additional-table migrations).
"""
import logging
from datetime import datetime, timezone

from flask import Flask, jsonify, render_template, request
from flask_sqlalchemy import SQLAlchemy  # noqa: F401  (via extensions)

from app.extensions import db
from app.security import get_csrf_token, register_csrf_protection

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
log = logging.getLogger("cloud_guardian")


def create_app(config_object=None) -> Flask:
    app = Flask(__name__)

    if config_object is not None:
        app.config.from_object(config_object)
    else:
        from config import get_config

        app.config.from_object(get_config())

    # ------------------------------------------------------------------
    # Extensions
    # ------------------------------------------------------------------
    db.init_app(app)

    from app.models import (
        AppSetting,
        AuditLog,
        AwsAccount,
        CloudResource,
        CostRecord,
        MlPrediction,
        ModelTrainingRun,
        NotificationDevice,
        NotificationSetting,
        Recommendation,
        ResourceAlert,
        User,
    )  # noqa: F401 - ensure all models are registered on db.metadata

    # ------------------------------------------------------------------
    # Security (CSRF on all POST/PUT/DELETE; disabled while unit-testing)
    # ------------------------------------------------------------------
    if not app.config.get("TESTING"):
        register_csrf_protection(app)

    # ------------------------------------------------------------------
    # Blueprints
    # ------------------------------------------------------------------
    from app.routes.auth import auth_bp
    from app.routes.dashboard import dash_bp
    from app.routes.aws import aws_bp
    from app.routes.resources import resources_bp
    from app.routes.idle import idle_bp
    from app.routes.ml import ml_bp
    from app.routes.anomaly import anomaly_bp
    from app.routes.cost import cost_bp
    from app.routes.forecast import forecast_bp
    from app.routes.recommendations import rec_bp
    from app.routes.alerts import alerts_bp
    from app.routes.reports import reports_bp
    from app.routes.admin import admin_bp
    from app.routes.history import history_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dash_bp)
    app.register_blueprint(aws_bp)
    app.register_blueprint(resources_bp)
    app.register_blueprint(idle_bp)
    app.register_blueprint(ml_bp)
    app.register_blueprint(anomaly_bp)
    app.register_blueprint(cost_bp)
    app.register_blueprint(forecast_bp)
    app.register_blueprint(rec_bp)
    app.register_blueprint(alerts_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(history_bp)

    # ------------------------------------------------------------------
    # Template globals & filters
    # ------------------------------------------------------------------
    @app.context_processor
    def inject_globals():
        from app.security import current_user

        user = current_user()
        return {
            "csrf_token": get_csrf_token,
            "current_user": user,
            "app_name": "Cloud Guardian",
            "app_full_name": "Smart Cloud Cost & Idle Resource Guardian",
        }

    @app.template_filter("money")
    def money_filter(value, currency="USD"):
        try:
            return f"{currency} {float(value):,.2f}"
        except (TypeError, ValueError):
            return f"{currency} 0.00"

    @app.template_filter("pct")
    def pct_filter(value):
        try:
            return f"{float(value):.1f}%"
        except (TypeError, ValueError):
            return "0.0%"

    @app.template_filter("dt")
    def dt_filter(value):
        if value in (None, ""):
            return "-"
        return value.isoformat(sep=" ", timespec="seconds") if isinstance(value, datetime) else str(value)

    @app.template_filter("human_bytes")
    def human_bytes_filter(value):
        try:
            num = float(value)
        except (TypeError, ValueError):
            return "0 B"
        for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
            if abs(num) < 1024.0:
                return f"{num:,.1f} {unit}"
            num /= 1024.0
        return f"{num:,.1f} EB"

    # ------------------------------------------------------------------
    # Error handlers
    # ------------------------------------------------------------------
    @app.errorhandler(403)
    def forbidden(err):
        if request.path.startswith("/api/") or request.is_json:
            return jsonify(ok=False, error="Forbidden"), 403
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def not_found(err):
        if request.path.startswith("/api/") or request.is_json:
            return jsonify(ok=False, error="Not found"), 404
        return render_template("errors/404.html"), 404

    @app.errorhandler(500)
    def server_error(err):
        db.session.rollback()
        log.exception("Unhandled server error on %s", request.path)
        if request.path.startswith("/api/") or request.is_json:
            return jsonify(ok=False, error="Internal server error"), 500
        return render_template("errors/500.html"), 500

    @app.errorhandler(Exception)
    def unhandled(err):
        from werkzeug.exceptions import HTTPException

        if isinstance(err, HTTPException):
            return err
        return server_error(err)

    # ------------------------------------------------------------------
    # Health + CLI
    # ------------------------------------------------------------------
    @app.route("/health")
    def health():
        from sqlalchemy import text

        db_ok, db_error = True, None
        try:
            db.session.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover
            db_ok, db_error = False, str(exc)
        return jsonify(
            ok=True,
            status="running",
            database_ok=db_ok,
            database_error=db_error,
            server_time_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )

    @app.cli.command("init-app")
    def init_app_command():
        """Apply additional-table migrations (users, audit, notifications,
        settings, model history) without touching the existing schema."""
        from database.migrate import apply_migrations

        with app.app_context():
            applied = apply_migrations(verbose=True)
            print(f"Applied {applied} migration file(s).")

    return app
