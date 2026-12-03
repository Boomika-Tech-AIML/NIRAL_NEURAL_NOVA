"""
AWS integration service (Boto3).

- Credentials come ONLY from the standard AWS credential chain / IAM profile
  / optional environment keys (.env). Secret keys are never stored in the DB
  and never sent to the frontend.
- EC2: describe_instances across the configured regions.
- CloudWatch: CPUUtilization, NetworkIn/Out (AWS/EC2 namespace) and
  mem_used_percent (CWAgent namespace - requires CloudWatch Agent).
- Cost Explorer: daily cost by service, best-effort cost by resource,
  month-to-date total.
- Sync results are persisted into the existing cloud_guardian tables
  (aws_accounts / cloud_resources / resource_metrics / cost_records).
"""
import logging
from datetime import date, datetime, timedelta, timezone

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    ProfileNotFound,
)
from sqlalchemy import select

from app.extensions import db
from app.models import AwsAccount, CloudResource, CostRecord, ResourceMetric
from app.services import pricing
from app.services.settings_service import get_sync_regions
from app.utils import utcnow

log = logging.getLogger("cloud_guardian.aws")

# Fallback region list when DescribeRegions is not permitted.
COMMON_REGIONS = [
    "us-east-1", "us-east-2", "us-west-1", "us-west-2",
    "eu-west-1", "eu-west-2", "eu-west-3", "eu-central-1",
    "ap-south-1", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1",
    "ca-central-1", "sa-east-1", "ap-east-1", "me-south-1",
]

BOTO_CONFIG = BotoConfig(
    retries={"max_attempts": 3, "mode": "standard"},
    connect_timeout=20,
    read_timeout=60,
)

# Family memory-per-vCPU ratios used for *estimates* only.
_FAMILY_GB_PER_VCPU = {
    "t1": 2, "t2": 4, "t3": 4, "t3a": 4, "t4g": 4,
    "m1": 2, "m2": 4, "m3": 4, "m4": 4, "m5": 4, "m5a": 4, "m5ad": 4, "m5d": 4,
    "m6i": 4, "m6a": 4, "m6g": 4, "m7g": 4,
    "c1": 1, "c3": 2, "c4": 2, "c5": 2, "c5a": 2, "c5d": 2, "c6i": 2, "c6a": 2,
    "c6g": 2, "c7g": 2,
    "r3": 8, "r4": 8, "r5": 8, "r5a": 8, "r5b": 8, "r5d": 8, "r6i": 8, "r6g": 8,
    "x1": 32, "x1e": 64, "i2": 8, "i3": 8, "i3en": 16, "d2": 16, "d3": 16,
    "g2": 2, "g3": 4, "g4dn": 4, "p2": 8, "p3": 8, "p4d": 8, "inf1": 4,
    "a1": 4, "mac1": 32, "f1": 15,
}


def _friendly_error(exc: Exception) -> str:
    """Convert botocore exceptions into short, user-readable messages
    (without leaking credentials)."""
    if isinstance(exc, NoCredentialsError):
        return "No AWS credentials found. Configure ~/.aws/credentials, an IAM profile, or AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY in .env."
    if isinstance(exc, ProfileNotFound):
        return f"AWS profile not found: {exc}"
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "Unknown")
        msg = exc.response.get("Error", {}).get("Message", "")
        if code in ("AuthFailure", "UnauthorizedOperation", "AccessDenied"):
            return f"AWS permission denied ({code}). Check IAM permissions: {msg}"
        if code == "InvalidClientTokenId":
            return "AWS rejected the credentials (InvalidClientTokenId). Check the access key id/secret."
        if code in ("Throttling", "RequestLimitExceeded", "ThrottlingException"):
            return "AWS throttled the request (too many calls). Try again shortly."
        return f"AWS API error [{code}]: {msg}"
    if isinstance(exc, BotoCoreError):
        return f"AWS connection problem: {exc.__class__.__name__}. Check network/DNS/proxy."
    return str(exc)


# ---------------------------------------------------------------------------
# Session / connection management
# ---------------------------------------------------------------------------
def create_session():
    """Build a boto3 Session from app configuration. Returns (session, error)."""
    cfg_access = current_config("AWS_ACCESS_KEY_ID")
    cfg_secret = current_config("AWS_SECRET_ACCESS_KEY")
    profile = current_config("AWS_PROFILE")
    try:
        if cfg_access and cfg_secret:
            session = boto3.Session(
                aws_access_key_id=cfg_access,
                aws_secret_access_key=cfg_secret,
                region_name=current_config("AWS_DEFAULT_REGION"),
            )
        elif profile:
            session = boto3.Session(profile_name=profile)
        else:
            # default chain: env vars -> ~/.aws/credentials -> IAM role
            session = boto3.Session()
            if not (session.get_credentials() or boto3.Session().get_credentials()):
                # boto3 defers credential lookup; detect early with a probe call
                session.get_credentials()
        if session.get_credentials() is None:
            return None, "No AWS credentials available. Configure credentials (IAM profile, ~/.aws/credentials, environment variables, or .env)."
        return session, None
    except ProfileNotFound as exc:
        return None, _friendly_error(exc)
    except Exception as exc:  # pragma: no cover - defensive
        return None, _friendly_error(exc)


def current_config(key):
    import os
    from flask import current_app

    try:
        value = current_app.config.get(key)
        if value:
            return value
    except RuntimeError:
        pass

        from config import get_config

        return getattr(get_config(), key, None) or os.environ.get(key) or None 


def test_connection() -> dict:
    """Verify credentials with STS GetCallerIdentity."""
    session, err = create_session()
    if err:
        return {"connected": False, "error": err}
    try:
        sts = session.client("sts", config=BOTO_CONFIG)
        identity = sts.get_caller_identity()
        region = session.region_name or current_config("AWS_DEFAULT_REGION")
        return {
            "connected": True,
            "account_number": identity.get("Account"),
            "arn": identity.get("Arn"),
            "region": region,
            "error": None,
        }
    except Exception as exc:
        return {"connected": False, "error": _friendly_error(exc)}


def list_regions(session=None) -> list[str]:
    """Region names available to the account (falls back to a common list)."""
    session = session or create_session()[0]
    if session:
        try:
            ec2 = session.client("ec2", config=BOTO_CONFIG)
            resp = ec2.describe_regions(AllRegions=False)
            return sorted(r["RegionName"] for r in resp.get("Regions", []))
        except Exception as exc:
            log.warning("describe_regions failed (%s); using common list", exc)
    return COMMON_REGIONS


def client_for(session, service: str, region: str):
    return session.client(service, region_name=region, config=BOTO_CONFIG)


# ---------------------------------------------------------------------------
# EC2 inventory sync
# ---------------------------------------------------------------------------
def _estimate_specs(instance_type: str | None) -> tuple[int | None, float | None]:
    """ESTIMATED vCPU / memory GB from the instance type name (display only)."""
    if not instance_type or "." not in instance_type:
        return None, None
    family, size = instance_type.split(".", 1)
    vcpu = pricing._SIZE_VCPU.get(size)
    if vcpu is None:
        return None, None
    gb = _FAMILY_GB_PER_VCPU.get(family)
    return vcpu, round(vcpu * gb, 1) if gb else None


def _instance_to_row_values(instance: dict, region: str) -> dict:
    tags = {t["Key"]: t["Value"] for t in instance.get("Tags", []) if "Key" in t}
    state = (instance.get("State") or {}).get("Name", "unknown").upper()
    state = state if state in ("PENDING", "RUNNING", "STOPPED", "TERMINATED") else "UNKNOWN"
    instance_type = instance.get("InstanceType")
    platform = instance.get("Platform")  # 'windows' or absent (linux)
    if not platform:
        detail = instance.get("PlatformDetails", "Linux")
        operating_system = detail
    else:
        operating_system = "Windows"
    vcpu, mem = _estimate_specs(instance_type)
    return {
        "cloud_resource_id": instance["InstanceId"],
        "resource_name": tags.get("Name"),
        "region": region,
        "instance_type": instance_type,
        "operating_system": operating_system,
        "resource_state": state,
        "vcpu_count": vcpu,
        "memory_gb": mem,
        "private_ip": instance.get("PrivateIpAddress"),
        "public_ip": instance.get("PublicIpAddress"),
        "launch_time": instance.get("LaunchTime"),
        "tags": tags,
    }


def sync_instances(session, account: AwsAccount, regions: list[str], summary: dict) -> None:
    """Upsert EC2 inventory for each region; mark resources that disappeared
    as TERMINATED."""
    now = utcnow()
    for region in regions:
        try:
            ec2 = client_for(session, "ec2", region)
            paginator = ec2.get_paginator("describe_instances")
            seen_ids: set[str] = set()
            for page in paginator.paginate():
                for reservation in page.get("Reservations", []):
                    for inst in reservation.get("Instances", []):
                        values = _instance_to_row_values(inst, region)
                        seen_ids.add(values["cloud_resource_id"])
                        _upsert_resource(account, values, now)
                        summary["instances_synced"] += 1
            # resources of this region that no longer exist in AWS
            existing = db.session.scalars(
                select(CloudResource).where(
                    CloudResource.account_id == account.account_id,
                    CloudResource.region == region,
                    CloudResource.resource_type == "EC2",
                )
            ).all()
            for row in existing:
                if row.cloud_resource_id not in seen_ids and row.resource_state != "TERMINATED":
                    row.resource_state = "TERMINATED"
            summary["regions_synced"].append(region)
        except Exception as exc:
            msg = f"Region {region}: {_friendly_error(exc)}"
            summary["errors"].append(msg)
            log.warning("EC2 sync failed for %s: %s", region, exc)


def _upsert_resource(account: AwsAccount, values: dict, now: datetime) -> CloudResource:
    row = db.session.scalar(
        select(CloudResource).where(
            CloudResource.account_id == account.account_id,
            CloudResource.region == values["region"],
            CloudResource.cloud_resource_id == values["cloud_resource_id"],
        )
    )
    if row is None:
        row = CloudResource(
            account_id=account.account_id,
            provider="AWS",
            resource_type="EC2",
            first_seen_at=now,
            created_at=now,
            **{k: v for k, v in values.items() if k not in ("private_ip", "public_ip", "launch_time", "tags")},
        )
        db.session.add(row)
        db.session.flush()
    else:
        for key in ("resource_name", "instance_type", "operating_system",
                    "resource_state", "vcpu_count", "memory_gb"):
            if values[key] is not None or key != "resource_name":
                setattr(row, key, values[key])
    row.last_seen_at = now
    return row


# ---------------------------------------------------------------------------
# CloudWatch metrics collection
# ---------------------------------------------------------------------------
def collect_resource_metrics(session, account: AwsAccount, days: int = 7) -> int:
    """Fetch hourly CloudWatch metrics for RUNNING instances of the account
    and store them in resource_metrics (AWS_CLOUDWATCH source).

    Returns the number of metric rows saved. Memory requires the CloudWatch
    Agent (CWAgent namespace); when absent, memory stays NULL.
    """
    saved = 0
    end = utcnow()
    start = end - timedelta(days=days)
    resources = db.session.scalars(
        select(CloudResource).where(
            CloudResource.account_id == account.account_id,
            CloudResource.resource_state == "RUNNING",
        )
    ).all()

    by_region: dict[str, list[CloudResource]] = {}
    for res in resources:
        by_region.setdefault(res.region, []).append(res)

    for region, res_list in by_region.items():
        try:
            cw = client_for(session, "cloudwatch", region)
            for res in res_list:
                saved += _fetch_instance_metrics(cw, res, start, end)
        except Exception as exc:
            log.warning("CloudWatch collection failed for %s: %s", region, exc)
    db.session.commit()
    return saved


def _naive(ts: datetime) -> datetime:
    """CloudWatch returns tz-aware UTC datetimes; the DB stores naive UTC."""
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts


def _fetch_instance_metrics(cw, res: CloudResource, start: datetime, end: datetime) -> int:
    """Query one instance's metrics over the window (hourly datapoints)."""
    instance_id = res.cloud_resource_id
    queries = [
        ("cpu", "AWS/EC2", "CPUUtilization", "Average"),
        ("net_in", "AWS/EC2", "NetworkIn", "Sum"),
        ("net_out", "AWS/EC2", "NetworkOut", "Sum"),
        ("disk_read", "AWS/EC2", "DiskReadBytes", "Sum"),
        ("disk_write", "AWS/EC2", "DiskWriteBytes", "Sum"),
    ]
    data: dict[str, dict[datetime, float]] = {}
    for key, namespace, metric, stat in queries:
        try:
            resp = cw.get_metric_data(
                MetricDataQueries=[
                    {
                        "Id": f"q_{key}",
                        "MetricStat": {
                            "Metric": {
                                "Namespace": namespace,
                                "MetricName": metric,
                                "Dimensions": [{"Name": "InstanceId", "Value": instance_id}],
                            },
                            "Period": 3600,
                            "Stat": stat,
                        },
                        "ReturnData": True,
                    }
                ],
                StartTime=start,
                EndTime=end,
            )
            data[key] = {
                p["Timestamp"]: p["Value"] for p in resp.get("MetricDataResults", [{}])[0].get("Values", [])
            }
        except Exception as exc:
            log.warning("metric %s for %s failed: %s", metric, instance_id, exc)
            data[key] = {}

    # CloudWatch Agent memory (optional)
    mem_data: dict[datetime, float] = {}
    try:
        resp = cw.get_metric_data(
            MetricDataQueries=[
                {
                    "Id": "q_mem",
                    "MetricStat": {
                        "Metric": {
                            "Namespace": "CWAgent",
                            "MetricName": "mem_used_percent",
                            "Dimensions": [{"Name": "InstanceId", "Value": instance_id}],
                        },
                        "Period": 3600,
                        "Stat": "Average",
                    },
                    "ReturnData": True,
                }
            ],
            StartTime=start,
            EndTime=end,
        )
        mem_data = {
            p["Timestamp"]: p["Value"] for p in resp.get("MetricDataResults", [{}])[0].get("Values", [])
        }
    except Exception:
        mem_data = {}

    all_times = sorted(
        set(data.get("cpu", {}).keys()) | set(mem_data.keys())
        | set(data.get("net_in", {}).keys()) | set(data.get("net_out", {}).keys())
    )
    if not all_times:
        return 0

    existing_times = set(
        db.session.scalars(
            select(ResourceMetric.metric_time).where(
                ResourceMetric.resource_id == res.resource_id,
                ResourceMetric.data_source == "AWS_CLOUDWATCH",
                ResourceMetric.metric_time >= start,
            )
        ).all()
    )
    saved = 0
    for ts in all_times:
        if ts in existing_times:
            continue
        cpu_val = data.get("cpu", {}).get(ts)
        net_in = data.get("net_in", {}).get(ts)
        net_out = data.get("net_out", {}).get(ts)
        disk_r = data.get("disk_read", {}).get(ts)
        disk_w = data.get("disk_write", {}).get(ts)
        db.session.add(
            ResourceMetric(
                resource_id=res.resource_id,
                metric_time=_naive(ts).replace(microsecond=0),
                cpu_utilization_pct=round(cpu_val, 2) if cpu_val is not None else None,
                memory_utilization_pct=round(mem_data[ts], 2) if ts in mem_data else None,
                network_in_bytes=int(net_in) if net_in is not None else None,
                network_out_bytes=int(net_out) if net_out is not None else None,
                disk_read_bytes=int(disk_r) if disk_r is not None else None,
                disk_write_bytes=int(disk_w) if disk_w is not None else None,
                data_source="AWS_CLOUDWATCH",
                created_at=utcnow(),
            )
        )
        saved += 1
    db.session.commit()
    return saved


# ---------------------------------------------------------------------------
# Cost Explorer sync
# ---------------------------------------------------------------------------
def sync_costs(session, account: AwsAccount, days: int = 30) -> dict:
    """Pull daily cost by service (and best-effort by resource) from AWS
    Cost Explorer into cost_records. Returns {'days': n, 'resource_level': bool,
    'error': str|None}."""
    ce = client_for(session, "ce", current_config("AWS_DEFAULT_REGION") or "us-east-1")
    end = date.today()
    start = end - timedelta(days=days - 1)
    result = {"days": 0, "resource_level": False, "error": None}

    # Delete + re-insert the window for idempotency (same data_source)
    db.session.query(CostRecord).filter(
        CostRecord.account_id == account.account_id,
        CostRecord.data_source == "AWS_COST_EXPLORER",
        CostRecord.billing_date >= start,
        CostRecord.billing_date <= end,
    ).delete(synchronize_session=False)

    try:
        resp = ce.get_cost_and_usage(
            TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
            Granularity="DAILY",
            Metrics=["UnblendedCost"],
            GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
        )
        rows: list[CostRecord] = []
        for day in resp.get("ResultsByTime", []):
            billing_date = datetime.strptime(day["TimePeriod"]["Start"], "%Y-%m-%d").date()
            for group in day.get("Groups", []):
                service = group["Keys"][0][:100] if group.get("Keys") else "Unknown"
                amount = float(group["Metrics"]["UnblendedCost"]["Amount"] or 0)
                if amount == 0:
                    continue
                rows.append(
                    CostRecord(
                        account_id=account.account_id,
                        resource_id=None,
                        billing_date=billing_date,
                        service_name=service,
                        usage_type=None,
                        amount=round(amount, 4),
                        currency=group["Metrics"]["UnblendedCost"]["Unit"][:3] or "USD",
                        data_source="AWS_COST_EXPLORER",
                        created_at=utcnow(),
                    )
                )
        db.session.add_all(rows)
        result["days"] = len({r.billing_date for r in rows})
    except Exception as exc:
        result["error"] = _friendly_error(exc)
        log.warning("Cost Explorer service sync failed: %s", exc)

    # Resource-level costs (requires Cost Explorer resource-level data
    # activation + cost allocation tags). Best effort - never fatal.
    try:
        r_start = end - timedelta(days=min(days, 7) - 1)
        resp = ce.get_cost_and_usage(
            TimePeriod={"Start": r_start.isoformat(), "End": end.isoformat()},
            Granularity="DAILY",
            Metrics=["UnblendedCost"],
            GroupBy=[{"Type": "DIMENSION", "Key": "RESOURCE"}],
        )
        id_map = {
            r.cloud_resource_id: r.resource_id
            for r in db.session.scalars(
                select(CloudResource).where(CloudResource.account_id == account.account_id)
            ).all()
        }
        rows: list[CostRecord] = []
        for day in resp.get("ResultsByTime", []):
            billing_date = datetime.strptime(day["TimePeriod"]["Start"], "%Y-%m-%d").date()
            for group in day.get("Groups", []):
                key = group["Keys"][0] if group.get("Keys") else ""
                if not key or key == "NoResourceKey":
                    continue
                amount = float(group["Metrics"]["UnblendedCost"]["Amount"] or 0)
                if amount == 0:
                    continue
                resource_id = None
                for aws_id, rid in id_map.items():
                    if aws_id in key:
                        resource_id = rid
                        break
                rows.append(
                    CostRecord(
                        account_id=account.account_id,
                        resource_id=resource_id,
                        billing_date=billing_date,
                        service_name="EC2-Resource",
                        usage_type=key[:150],
                        amount=round(amount, 4),
                        currency=group["Metrics"]["UnblendedCost"]["Unit"][:3] or "USD",
                        data_source="AWS_COST_EXPLORER",
                        created_at=utcnow(),
                    )
                )
        db.session.add_all(rows)
        result["resource_level"] = bool(rows)
    except Exception as exc:
        result["resource_error"] = _friendly_error(exc)

    db.session.commit()
    return result


# ---------------------------------------------------------------------------
# Full account synchronization
# ---------------------------------------------------------------------------
def sync_account(account: AwsAccount, days_metrics: int = 7, days_costs: int = 30) -> dict:
    """Connect, then sync instances + metrics + costs. Updates the account
    row (status / last_sync_at) and raises SYNC_ERROR alerts on failures."""
    from app.models import ResourceAlert
    from app.services.notification_service import dispatch_alert_notifications

    summary = {
        "instances_synced": 0,
        "metrics_saved": 0,
        "regions_synced": [],
        "cost_days": 0,
        "cost_resource_level": False,
        "errors": [],
    }
    session, err = create_session()
    if err:
        account.connection_status = "ERROR"
        summary["errors"].append(err)
        _record_sync_error(account, err)
        db.session.commit()
        return summary

    try:
        sts = client_for(session, "sts", current_config("AWS_DEFAULT_REGION") or "us-east-1")
        identity = sts.get_caller_identity()
        account.aws_account_number = identity.get("Account") or account.aws_account_number
    except Exception as exc:
        err = _friendly_error(exc)
        account.connection_status = "ERROR"
        summary["errors"].append(err)
        _record_sync_error(account, err)
        db.session.commit()
        return summary

    regions = get_sync_regions(account.default_region)
    try:
        sync_instances(session, account, regions, summary)
        db.session.commit()
        summary["metrics_saved"] = collect_resource_metrics(session, account, days=days_metrics)
        cost_result = sync_costs(session, account, days=days_costs)
        summary["cost_days"] = cost_result["days"]
        summary["cost_resource_level"] = cost_result["resource_level"]
        if cost_result.get("error"):
            summary["errors"].append("Cost Explorer: " + cost_result["error"])
        account.connection_status = "CONNECTED"
        # (partial region/cost errors are reported in summary["errors"],
        #  but the account connection itself succeeded)
    except Exception as exc:
        err = _friendly_error(exc)
        account.connection_status = "ERROR"
        summary["errors"].append(err)
        _record_sync_error(account, err)

    account.last_sync_at = utcnow()
    db.session.commit()
    return summary


def _record_sync_error(account: AwsAccount, message: str) -> None:
    from app.models import ResourceAlert
    from app.services.notification_service import dispatch_alert_notifications

    alert = ResourceAlert(
        account_id=account.account_id,
        resource_id=None,
        alert_type="SYNC_ERROR",
        severity="HIGH",
        alert_title="AWS synchronization failed",
        alert_message=message[:2000],
        status="OPEN",
        detected_at=utcnow(),
    )
    db.session.add(alert)
    db.session.commit()
    dispatch_alert_notifications(alert)
