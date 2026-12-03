"""Authentication & audit models (additional application tables,
created by database/migrations/001_add_application_tables.sql)."""
from sqlalchemy import BigInteger, Boolean, DateTime, Enum, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db

ROLES = ("ADMIN", "VIEWER")


class User(db.Model):
    __tablename__ = "users"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    email: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        Enum("ADMIN", "VIEWER", name="user_role_enum"), nullable=False, default="VIEWER"
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    last_login_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)

    # ------------------------------------------------------------------
    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        try:
            return check_password_hash(self.password_hash, raw_password)
        except ValueError:
            return False

    def is_admin(self) -> bool:
        return self.role == "ADMIN"

    def to_dict(self) -> dict:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "email": self.email,
            "role": self.role,
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat(sep=" ", timespec="seconds")
            if self.created_at
            else None,
            "last_login_at": self.last_login_at.isoformat(sep=" ", timespec="seconds")
            if self.last_login_at
            else None,
        }


class AuditLog(db.Model):
    """Who did what, to which resource, and when."""

    __tablename__ = "audit_logs"

    log_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(60), nullable=True)
    resource_ref: Mapped[str | None] = mapped_column(String(150), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)

    def to_dict(self) -> dict:
        return {
            "log_id": self.log_id,
            "user_id": self.user_id,
            "username": self.username,
            "action": self.action,
            "resource_type": self.resource_type,
            "resource_ref": self.resource_ref,
            "detail": self.detail,
            "ip_address": self.ip_address,
            "created_at": self.created_at.isoformat(sep=" ", timespec="seconds")
            if self.created_at
            else None,
        }
