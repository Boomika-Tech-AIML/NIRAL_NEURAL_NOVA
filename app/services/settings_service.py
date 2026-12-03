"""
Settings service: reads/writes the singleton notification_settings row and
derived monitoring parameters (idle thresholds, budget, sync regions).

Values fall back to config.py / .env when not overridden in the DB.
"""
from flask import current_app

from app.crypto import decrypt_secret, encrypt_secret
from app.extensions import db
from app.models import AppSetting, NotificationSetting
from app.utils import utcnow

SYNC_REGIONS_KEY = "aws_sync_regions"


def get_settings_row(create: bool = True) -> NotificationSetting:
    row = db.session.get(NotificationSetting, 1)
    if row is None and create:
        row = NotificationSetting(id=1)
        db.session.add(row)
        db.session.commit()
    return row


def get_effective_settings() -> dict:
    """Effective settings = DB row overlaid on .env defaults."""
    cfg = current_app.config
    row = get_settings_row()
    data = row.to_dict(include_secret=True)
    data["smtp_password_set"] = bool(decrypt_secret(row.smtp_password_encrypted))
    # fallbacks from environment
    if not data["smtp_host"]:
        data["smtp_host"] = cfg.get("SMTP_HOST", "")
    if not data["smtp_port"]:
        data["smtp_port"] = cfg.get("SMTP_PORT", 587)
    if not data["smtp_user"]:
        data["smtp_user"] = cfg.get("SMTP_USER", "")
    if not data["mail_from"]:
        data["mail_from"] = cfg.get("MAIL_FROM", "")
    if not data["mail_to"]:
        data["mail_to"] = cfg.get("MAIL_TO", "")
    if not data["fcm_credentials_path"]:
        data["fcm_credentials_path"] = cfg.get("FCM_CREDENTIALS_PATH", "")
    if not data["fcm_project_id"]:
        data["fcm_project_id"] = cfg.get("FCM_PROJECT_ID", "")
    if not data["budget_monthly_usd"]:
        data["budget_monthly_usd"] = cfg.get("MONTHLY_BUDGET_USD", 0.0)
    return data


def get_smtp_password() -> str | None:
    row = get_settings_row()
    pw = decrypt_secret(row.smtp_password_encrypted)
    if pw:
        return pw
    return current_app.config.get("SMTP_PASSWORD") or None


def update_email_settings(form: dict) -> None:
    """form keys: email_enabled, smtp_host, smtp_port, smtp_user,
    smtp_password (optional, only changed when non-empty), smtp_use_tls,
    mail_from, mail_to"""
    row = get_settings_row()
    row.email_enabled = bool(form.get("email_enabled"))
    row.smtp_host = (form.get("smtp_host") or "").strip()[:150] or None
    try:
        row.smtp_port = int(form.get("smtp_port") or 587)
    except (TypeError, ValueError):
        row.smtp_port = 587
    row.smtp_user = (form.get("smtp_user") or "").strip()[:150] or None
    password = form.get("smtp_password")
    if password:  # empty = keep existing password
        row.smtp_password_encrypted = encrypt_secret(str(password))
    row.smtp_use_tls = bool(form.get("smtp_use_tls"))
    row.mail_from = (form.get("mail_from") or "").strip()[:150] or None
    row.mail_to = (form.get("mail_to") or "").strip()[:500] or None
    row.updated_at = utcnow()
    db.session.commit()


def update_fcm_settings(form: dict) -> None:
    row = get_settings_row()
    row.fcm_enabled = bool(form.get("fcm_enabled"))
    row.fcm_project_id = (form.get("fcm_project_id") or "").strip()[:120] or None
    path = (form.get("fcm_credentials_path") or "").strip()[:300]
    if path:
        row.fcm_credentials_path = path
    row.updated_at = utcnow()
    db.session.commit()


def update_budget_and_thresholds(form: dict) -> dict:
    """Validates and stores budget + idle thresholds. Returns dict with
    error message if a value is invalid."""
    row = get_settings_row()
    try:
        budget = float(form.get("budget_monthly_usd") or 0)
        cpu_thr = float(form.get("idle_cpu_threshold") or 5)
        mem_thr = float(form.get("idle_memory_threshold") or 10)
        lookback = int(form.get("idle_lookback_days") or 7)
    except (TypeError, ValueError):
        return {"error": "Budget, thresholds and lookback must be numbers."}
    if budget < 0 or cpu_thr <= 0 or cpu_thr > 100 or mem_thr <= 0 or mem_thr > 100:
        return {"error": "Budget must be >= 0; thresholds must be within 1-100%."}
    if lookback < 1 or lookback > 90:
        return {"error": "Lookback period must be between 1 and 90 days."}
    row.budget_monthly_usd = budget
    row.idle_cpu_threshold = cpu_thr
    row.idle_memory_threshold = mem_thr
    row.idle_lookback_days = lookback
    row.updated_at = utcnow()
    db.session.commit()
    return {"ok": True}


def get_idle_thresholds() -> dict:
    """Thresholds used by idle detection (DB value overrides .env)."""
    row = get_settings_row(create=False)
    cfg = current_app.config
    return {
        "cpu_pct": float(row.idle_cpu_threshold) if row and row.idle_cpu_threshold else cfg["IDLE_CPU_THRESHOLD"],
        "memory_pct": float(row.idle_memory_threshold) if row and row.idle_memory_threshold else cfg["IDLE_MEMORY_THRESHOLD"],
        "lookback_days": int(row.idle_lookback_days) if row and row.idle_lookback_days else cfg["IDLE_LOOKBACK_DAYS"],
    }


def get_budget_monthly() -> float:
    row = get_settings_row(create=False)
    if row and row.budget_monthly_usd:
        return float(row.budget_monthly_usd)
    return float(current_app.config.get("MONTHLY_BUDGET_USD", 0.0))


def get_sync_regions(default_region: str) -> list[str]:
    """Regions to scan for EC2: app_settings key > .env > default region."""
    raw = AppSetting.get(SYNC_REGIONS_KEY, "")
    if raw and raw.strip():
        return [r.strip() for r in raw.split(",") if r.strip()]
    env_regions = current_app.config.get("AWS_SYNC_REGIONS") or []
    return env_regions or [default_region]


def set_sync_regions(regions: list[str]) -> None:
    cleaned = sorted({r.strip() for r in regions if r and r.strip()})
    AppSetting.set(SYNC_REGIONS_KEY, ",".join(cleaned), "Regions scanned during AWS sync")
    db.session.commit()
