"""SQLAlchemy models mapped onto the existing `cloud_guardian` schema
(7 tables + 2 views from cloud_guardian_mysql_setup.sql) plus the
additional application tables (users, audit logs, notification settings,
notification devices, app settings, model training history) created by
database/migrations/001_add_application_tables.sql.
"""

from .core import AwsAccount, CloudResource, CostRecord, ResourceMetric
from .auth import AuditLog, User
from .ml import MlPrediction, ModelTrainingRun
from .workflow import Recommendation, ResourceAlert
from .notifications import AppSetting, NotificationDevice, NotificationSetting

__all__ = [
    "AwsAccount",
    "CloudResource",
    "ResourceMetric",
    "CostRecord",
    "MlPrediction",
    "ModelTrainingRun",
    "Recommendation",
    "ResourceAlert",
    "User",
    "AuditLog",
    "NotificationSetting",
    "NotificationDevice",
    "AppSetting",
]
