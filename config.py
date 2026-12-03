"""
Smart Cloud Cost & Idle Resource Guardian - application configuration.

All secrets come from environment variables (loaded from the local .env file
by python-dotenv). Nothing sensitive is hardcoded here.
"""
import os
from urllib.parse import quote_plus
from datetime import timedelta

from dotenv import load_dotenv

# Load .env from the project root (the directory that contains config.py).
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _env_bool(name: str, default: str = "false") -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


class BaseConfig:
    """Base configuration shared by every environment."""

    # --- Flask ---
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-insecure-key-change-me")
    JSON_SORT_KEYS = False
    JSONIFY_PRETTYPRINT_REGULAR = False
    # Session cookie hardening (kept compatible with http://localhost on Windows)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
    MAX_CONTENT_LENGTH = 8 * 1024 * 1024  # reject request bodies > 8 MB

    # --- MySQL 8.0 (database `cloud_guardian`, user `guardian_app`) ---
    DB_HOST = os.environ.get("DB_HOST", "localhost")
    DB_PORT = _env_int("DB_PORT", 3306)
    DB_NAME = os.environ.get("DB_NAME", "cloud_guardian")
    DB_USER = os.environ.get("DB_USER", "guardian_app")
    DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
    SQLALCHEMY_DATABASE_URI = (
        f"mysql+pymysql://{DB_USER}:{quote_plus(DB_PASSWORD)}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
        "?charset=utf8mb4"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,     # survive idle MySQL timeouts
        "pool_recycle": 1800,
        "pool_size": 8,
        "max_overflow": 8,
    }

    # --- AWS ---
    AWS_ACCESS_KEY_ID = os.environ.get("AWS_ACCESS_KEY_ID", "") or None
    AWS_SECRET_ACCESS_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY", "") or None
    AWS_PROFILE = os.environ.get("AWS_PROFILE", "") or None
    AWS_DEFAULT_REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    AWS_SYNC_REGIONS = [
        r.strip()
        for r in os.environ.get("AWS_SYNC_REGIONS", "").split(",")
        if r.strip()
    ]
    AWS_PRICING_FALLBACK = _env_bool("AWS_PRICING_FALLBACK", "true")

    # --- Idle detection defaults (adjustable in the web UI, stored in DB) ---
    IDLE_CPU_THRESHOLD = _env_float("IDLE_CPU_THRESHOLD", 5.0)
    IDLE_MEMORY_THRESHOLD = _env_float("IDLE_MEMORY_THRESHOLD", 10.0)
    IDLE_LOOKBACK_DAYS = _env_int("IDLE_LOOKBACK_DAYS", 7)
    MONTHLY_BUDGET_USD = _env_float("MONTHLY_BUDGET_USD", 0.0)

    # --- Email / SMTP notifications ---
    SMTP_HOST = os.environ.get("SMTP_HOST", "")
    SMTP_PORT = _env_int("SMTP_PORT", 587)
    SMTP_USER = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_USE_TLS = _env_bool("SMTP_USE_TLS", "true")
    MAIL_FROM = os.environ.get("MAIL_FROM", "")
    MAIL_TO = os.environ.get("MAIL_TO", "")

    # --- Firebase Cloud Messaging ---
    FCM_CREDENTIALS_PATH = os.environ.get("FCM_CREDENTIALS_PATH", "")
    FCM_SERVER_KEY = os.environ.get("FCM_SERVER_KEY", "")
    FCM_PROJECT_ID = os.environ.get("FCM_PROJECT_ID", "")

    # --- Machine learning ---
    ML_MODEL_DIR = os.path.join(BASE_DIR, "ml_models", "saved_models")
    ML_MIN_TRAINING_SAMPLES = 50          # minimum metric rows to train RF
    ML_MIN_ANOMALY_SAMPLES = 30           # minimum metric rows for Isolation Forest
    ML_FORECAST_HORIZON_HOURS = 24        # usage prediction horizon

    # --- Reports ---
    REPORT_OUTPUT_DIR = os.path.join(BASE_DIR, "reports_output")


class DevelopmentConfig(BaseConfig):
    DEBUG = True


class TestingConfig(BaseConfig):
    TESTING = True
    # Tests may override SQLALCHEMY_DATABASE_URI (e.g. SQLite in-memory).
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "TEST_DATABASE_URI", BaseConfig.SQLALCHEMY_DATABASE_URI
    )
    WTF_CSRF_ENABLED = False


class ProductionConfig(BaseConfig):
    DEBUG = False
    # On HTTPS deployments also set these in the environment:
    #   SESSION_COOKIE_SECURE=true
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", "false")


CONFIG_BY_NAME = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}


def get_config():
    """Return the config class selected by FLASK_ENV (default: development)."""
    return CONFIG_BY_NAME.get(os.environ.get("FLASK_ENV", "development"), DevelopmentConfig)
