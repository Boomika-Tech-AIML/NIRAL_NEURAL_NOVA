"""Machine-learning persistence models.

`ml_predictions` already exists in the base schema; `model_training_history`
is an additional table (migration 001) that records every training run so the
UI can show model status, data availability and evaluation metrics honestly.
"""
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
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


class MlPrediction(db.Model):
    __tablename__ = "ml_predictions"

    prediction_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("aws_accounts.account_id"), nullable=False
    )
    resource_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("cloud_resources.resource_id"), nullable=True
    )
    prediction_type: Mapped[str] = mapped_column(
        Enum("IDLE_RISK", "ANOMALY", "COST_FORECAST", "UTILIZATION_CLASS", name="pred_type_enum"),
        nullable=False,
    )
    predicted_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    predicted_value: Mapped[Decimal | None] = mapped_column(Numeric(16, 4), nullable=True)
    confidence_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 5), nullable=True)
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    model_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    evaluation_window_start: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    evaluation_window_end: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    prediction_time: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True, default=utcnow)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)

    resource: Mapped["CloudResource | None"] = relationship()

    def to_dict(self) -> dict:
        return {
            "prediction_id": self.prediction_id,
            "account_id": self.account_id,
            "resource_id": self.resource_id,
            "prediction_type": self.prediction_type,
            "predicted_label": self.predicted_label,
            "predicted_value": float(self.predicted_value) if self.predicted_value is not None else None,
            "confidence_score": float(self.confidence_score) if self.confidence_score is not None else None,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "evaluation_window_start": self.evaluation_window_start.isoformat(sep=" ", timespec="seconds")
            if self.evaluation_window_start
            else None,
            "evaluation_window_end": self.evaluation_window_end.isoformat(sep=" ", timespec="seconds")
            if self.evaluation_window_end
            else None,
            "prediction_time": self.prediction_time.isoformat(sep=" ", timespec="seconds")
            if self.prediction_time
            else None,
            "explanation": self.explanation,
        }


class ModelTrainingRun(db.Model):
    __tablename__ = "model_training_history"

    run_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    model_version: Mapped[str] = mapped_column(String(50), nullable=False, default="v1")
    resource_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    metric_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    train_samples: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    mae: Mapped[float | None] = mapped_column(Numeric(12, 6), nullable=True)
    r2_score: Mapped[float | None] = mapped_column(Numeric(12, 6), nullable=True)
    anomaly_rate: Mapped[float | None] = mapped_column(Numeric(6, 5), nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("SUCCESS", "FAILED", "INSUFFICIENT_DATA", name="train_status_enum"),
        nullable=False,
    )
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    artifacts_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    trained_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trained_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "resource_id": self.resource_id,
            "metric_name": self.metric_name,
            "train_samples": self.train_samples,
            "mae": float(self.mae) if self.mae is not None else None,
            "r2_score": float(self.r2_score) if self.r2_score is not None else None,
            "anomaly_rate": float(self.anomaly_rate) if self.anomaly_rate is not None else None,
            "status": self.status,
            "message": self.message,
            "artifacts_path": self.artifacts_path,
            "trained_by": self.trained_by,
            "trained_at": self.trained_at.isoformat(sep=" ", timespec="seconds")
            if self.trained_at
            else None,
        }
