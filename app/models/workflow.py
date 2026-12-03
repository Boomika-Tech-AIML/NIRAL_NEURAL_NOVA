"""Recommendation & alert models (existing tables in the base schema)."""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.utils import utcnow


class Recommendation(db.Model):
    __tablename__ = "recommendations"

    recommendation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("aws_accounts.account_id"), nullable=False
    )
    resource_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("cloud_resources.resource_id"), nullable=True
    )
    prediction_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ml_predictions.prediction_id"), nullable=True
    )
    recommendation_type: Mapped[str] = mapped_column(
        Enum(
            "REVIEW_IDLE",
            "RIGHTSIZE",
            "REVIEW_STORAGE",
            "SCHEDULE_STOP",
            "INVESTIGATE_COST",
            "OTHER",
            name="rec_type_enum",
        ),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    estimated_monthly_saving: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(
        Enum("NEW", "REVIEWED", "APPROVED", "REJECTED", "IMPLEMENTED", name="rec_status_enum"),
        nullable=False,
        default="NEW",
    )
    requires_human_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=utcnow)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    account: Mapped["AwsAccount"] = relationship()
    resource: Mapped["CloudResource | None"] = relationship()

    def to_dict(self) -> dict:
        return {
            "recommendation_id": self.recommendation_id,
            "account_id": self.account_id,
            "resource_id": self.resource_id,
            "prediction_id": self.prediction_id,
            "recommendation_type": self.recommendation_type,
            "title": self.title,
            "description": self.description,
            "estimated_monthly_saving": float(self.estimated_monthly_saving)
            if self.estimated_monthly_saving is not None
            else None,
            "currency": self.currency,
            "status": self.status,
            "requires_human_approval": bool(self.requires_human_approval),
            "created_at": self.created_at.isoformat(sep=" ", timespec="seconds")
            if self.created_at
            else None,
            "reviewed_at": self.reviewed_at.isoformat(sep=" ", timespec="seconds")
            if self.reviewed_at
            else None,
            "resource_name": self.resource.display_name if self.resource else None,
        }


class ResourceAlert(db.Model):
    __tablename__ = "resource_alerts"

    alert_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("aws_accounts.account_id"), nullable=False
    )
    resource_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("cloud_resources.resource_id"), nullable=True
    )
    prediction_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ml_predictions.prediction_id"), nullable=True
    )
    alert_type: Mapped[str] = mapped_column(
        Enum(
            "IDLE_RESOURCE",
            "USAGE_ANOMALY",
            "COST_THRESHOLD",
            "SYNC_ERROR",
            "OTHER",
            name="alert_type_enum",
        ),
        nullable=False,
    )
    severity: Mapped[str] = mapped_column(
        Enum("INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL", name="severity_enum"),
        nullable=False,
        default="MEDIUM",
    )
    alert_title: Mapped[str] = mapped_column(String(180), nullable=False)
    alert_message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("OPEN", "ACKNOWLEDGED", "RESOLVED", "DISMISSED", name="alert_status_enum"),
        nullable=False,
        default="OPEN",
    )
    detected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    account: Mapped["AwsAccount"] = relationship()
    resource: Mapped["CloudResource | None"] = relationship()
    prediction: Mapped["MlPrediction | None"] = relationship()

    def to_dict(self) -> dict:
        return {
            "alert_id": self.alert_id,
            "account_id": self.account_id,
            "resource_id": self.resource_id,
            "prediction_id": self.prediction_id,
            "alert_type": self.alert_type,
            "severity": self.severity,
            "alert_title": self.alert_title,
            "alert_message": self.alert_message,
            "status": self.status,
            "detected_at": self.detected_at.isoformat(sep=" ", timespec="seconds")
            if self.detected_at
            else None,
            "resolved_at": self.resolved_at.isoformat(sep=" ", timespec="seconds")
            if self.resolved_at
            else None,
            "resource_name": self.resource.display_name if self.resource else None,
        }
