"""Models for the four existing data-collection tables:
aws_accounts, cloud_resources, resource_metrics, cost_records.
Column names/types match cloud_guardian_mysql_setup.sql exactly.
"""
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.utils import utcnow


class AwsAccount(db.Model):
    __tablename__ = "aws_accounts"

    account_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_name: Mapped[str] = mapped_column(String(100), nullable=False)
    aws_account_number: Mapped[str] = mapped_column(String(12), nullable=False, unique=True)
    default_region: Mapped[str] = mapped_column(String(30), nullable=False)
    connection_status: Mapped[str] = mapped_column(
        Enum("PENDING", "CONNECTED", "ERROR", "DISCONNECTED", name="conn_status"),
        nullable=False,
        default="PENDING",
    )
    last_sync_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True, default=utcnow)
    updated_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True, default=utcnow)

    resources: Mapped[list["CloudResource"]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )

    def to_dict(self) -> dict:
        return {
            "account_id": self.account_id,
            "account_name": self.account_name,
            "aws_account_number": self.aws_account_number,
            "default_region": self.default_region,
            "connection_status": self.connection_status,
            "last_sync_at": self.last_sync_at.isoformat(sep=" ", timespec="seconds")
            if self.last_sync_at
            else None,
        }


class CloudResource(db.Model):
    __tablename__ = "cloud_resources"

    resource_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("aws_accounts.account_id"), nullable=False
    )
    provider: Mapped[str] = mapped_column(Enum("AWS", name="provider_enum"), default="AWS")
    cloud_resource_id: Mapped[str] = mapped_column(String(150), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(60), nullable=False, default="EC2")
    resource_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    region: Mapped[str] = mapped_column(String(30), nullable=False)
    instance_type: Mapped[str | None] = mapped_column(String(60), nullable=True)
    operating_system: Mapped[str | None] = mapped_column(String(60), nullable=True)
    resource_state: Mapped[str] = mapped_column(
        Enum("PENDING", "RUNNING", "STOPPED", "TERMINATED", "UNKNOWN", name="state_enum"),
        nullable=False,
        default="UNKNOWN",
    )
    vcpu_count: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    memory_gb: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    first_seen_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True, default=utcnow)
    updated_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True, default=utcnow)

    account: Mapped[AwsAccount] = relationship(back_populates="resources")
    metrics: Mapped[list["ResourceMetric"]] = relationship(
        back_populates="resource", cascade="all, delete-orphan"
    )

    __table_args__ = (UniqueConstraint("account_id", "region", "cloud_resource_id"),)

    @property
    def display_name(self) -> str:
        return self.resource_name or self.cloud_resource_id

    def to_dict(self, include_metrics: bool = False) -> dict:
        data = {
            "resource_id": self.resource_id,
            "account_id": self.account_id,
            "cloud_resource_id": self.cloud_resource_id,
            "resource_type": self.resource_type,
            "resource_name": self.resource_name,
            "display_name": self.display_name,
            "region": self.region,
            "instance_type": self.instance_type,
            "operating_system": self.operating_system,
            "resource_state": self.resource_state,
            "vcpu_count": self.vcpu_count,
            "memory_gb": float(self.memory_gb) if self.memory_gb is not None else None,
            "first_seen_at": self.first_seen_at.isoformat(sep=" ", timespec="seconds")
            if self.first_seen_at
            else None,
            "last_seen_at": self.last_seen_at.isoformat(sep=" ", timespec="seconds")
            if self.last_seen_at
            else None,
        }
        if include_metrics:
            data["metrics"] = [m.to_dict() for m in self.metrics]
        return data


class ResourceMetric(db.Model):
    __tablename__ = "resource_metrics"

    metric_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    resource_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_resources.resource_id"), nullable=False
    )
    metric_time: Mapped[DateTime] = mapped_column(DateTime, nullable=False)
    cpu_utilization_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    memory_utilization_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    network_in_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    network_out_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    disk_read_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    disk_write_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    data_source: Mapped[str] = mapped_column(
        Enum("AWS_CLOUDWATCH", "SAMPLE", "MANUAL", name="metric_source_enum"),
        nullable=False,
        default="AWS_CLOUDWATCH",
    )
    created_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True, default=utcnow)

    resource: Mapped[CloudResource] = relationship(back_populates="metrics")

    __table_args__ = (UniqueConstraint("resource_id", "metric_time", "data_source"),)

    def to_dict(self) -> dict:
        return {
            "metric_time": self.metric_time.isoformat(sep=" ", timespec="seconds"),
            "cpu": float(self.cpu_utilization_pct) if self.cpu_utilization_pct is not None else None,
            "memory": float(self.memory_utilization_pct)
            if self.memory_utilization_pct is not None
            else None,
            "net_in": self.network_in_bytes,
            "net_out": self.network_out_bytes,
            "disk_read": self.disk_read_bytes,
            "disk_write": self.disk_write_bytes,
            "data_source": self.data_source,
        }


class CostRecord(db.Model):
    __tablename__ = "cost_records"

    cost_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("aws_accounts.account_id"), nullable=False
    )
    resource_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("cloud_resources.resource_id"), nullable=True
    )
    billing_date: Mapped[Date] = mapped_column(Date, nullable=False)
    service_name: Mapped[str] = mapped_column(String(100), nullable=False)
    usage_type: Mapped[str | None] = mapped_column(String(150), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    data_source: Mapped[str] = mapped_column(
        Enum("AWS_COST_EXPLORER", "SAMPLE", "MANUAL", name="cost_source_enum"),
        nullable=False,
        default="AWS_COST_EXPLORER",
    )
    created_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True, default=utcnow)

    account: Mapped[AwsAccount] = relationship()
    resource: Mapped[CloudResource | None] = relationship()

    def to_dict(self) -> dict:
        return {
            "billing_date": self.billing_date.isoformat(),
            "service_name": self.service_name,
            "usage_type": self.usage_type,
            "amount": float(self.amount),
            "currency": self.currency,
            "data_source": self.data_source,
        }
