"""Notification & application-settings models (additional tables,
created by database/migrations/001_add_application_tables.sql).

SMTP / FCM secrets are stored encrypted (Fernet, key derived from
SECRET_KEY) - see app/crypto.py.
"""
from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db


class NotificationSetting(db.Model):
    """Singleton row (id = 1) holding email / mobile / budget configuration."""

    __tablename__ = "notification_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    email_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    smtp_host: Mapped[str | None] = mapped_column(String(150), nullable=True)
    smtp_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    smtp_user: Mapped[str | None] = mapped_column(String(150), nullable=True)
    smtp_password_encrypted: Mapped[str | None] = mapped_column(String(500), nullable=True)
    smtp_use_tls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    mail_from: Mapped[str | None] = mapped_column(String(150), nullable=True)
    mail_to: Mapped[str | None] = mapped_column(String(500), nullable=True)
    fcm_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fcm_project_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    fcm_credentials_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    budget_monthly_usd: Mapped[float | None] = mapped_column(BigInteger, nullable=True)
    idle_cpu_threshold: Mapped[float | None] = mapped_column(BigInteger, nullable=True)
    idle_memory_threshold: Mapped[float | None] = mapped_column(BigInteger, nullable=True)
    idle_lookback_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)

    def to_dict(self, include_secret: bool = False) -> dict:
        data = {
            "email_enabled": bool(self.email_enabled),
            "smtp_host": self.smtp_host,
            "smtp_port": self.smtp_port,
            "smtp_user": self.smtp_user,
            "smtp_use_tls": bool(self.smtp_use_tls),
            "mail_from": self.mail_from,
            "mail_to": self.mail_to,
            "fcm_enabled": bool(self.fcm_enabled),
            "fcm_project_id": self.fcm_project_id,
            "fcm_credentials_path": self.fcm_credentials_path,
            "budget_monthly_usd": float(self.budget_monthly_usd or 0),
            "idle_cpu_threshold": float(self.idle_cpu_threshold or 5),
            "idle_memory_threshold": float(self.idle_memory_threshold or 10),
            "idle_lookback_days": int(self.idle_lookback_days or 7),
            "updated_at": self.updated_at.isoformat(sep=" ", timespec="seconds")
            if self.updated_at
            else None,
        }
        if include_secret:
            data["has_smtp_password"] = bool(self.smtp_password_encrypted)
        return data


class NotificationDevice(db.Model):
    """A mobile device registered for FCM push notifications."""

    __tablename__ = "notification_devices"

    device_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    device_name: Mapped[str] = mapped_column(String(100), nullable=False)
    platform: Mapped[str] = mapped_column(String(20), nullable=False, default="android")
    fcm_token: Mapped[str] = mapped_column(String(500), nullable=False)
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_sent_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    last_result: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("fcm_token", name="uq_fcm_token"),)

    def to_dict(self) -> dict:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "platform": self.platform,
            "user_id": self.user_id,
            "is_active": bool(self.is_active),
            "last_sent_at": self.last_sent_at.isoformat(sep=" ", timespec="seconds")
            if self.last_sent_at
            else None,
            "last_result": self.last_result,
            "created_at": self.created_at.isoformat(sep=" ", timespec="seconds")
            if self.created_at
            else None,
        }


class AppSetting(db.Model):
    """Simple key/value store for configuration that lives in the DB
    (monitoring periods, budgets, region lists...)."""

    __tablename__ = "app_settings"

    setting_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    setting_key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    setting_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)

    @staticmethod
    def get(key: str, default=None):
        row = db.session.query(AppSetting).filter_by(setting_key=key).first()
        return row.setting_value if row else default

    @staticmethod
    def set(key: str, value: str, description: str | None = None) -> None:
        row = db.session.query(AppSetting).filter_by(setting_key=key).first()
        if row:
            row.setting_value = value
            if description:
                row.description = description
        else:
            row = AppSetting(setting_key=key, setting_value=value, description=description)
            db.session.add(row)
