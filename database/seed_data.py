"""
SAMPLE DATA insertion script - clearly labelled as sample data.

Purpose: try the full application (idle detection, ML training, cost pages)
without AWS resources. Every inserted row uses data_source='SAMPLE' so it can
never be confused with real AWS data, and every page that displays it shows
the SAMPLE source.

Usage (virtualenv active, from project root):
    python database/seed_data.py            # insert sample account + 3 instances
    python database/seed_data.py --remove   # delete ONLY sample data again

The script NEVER deletes or overwrites existing AWS_CLOUDWATCH /
AWS_COST_EXPLORER rows and never touches the users/audit tables.
"""
import argparse
import math
import os
import random
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import (  # noqa: E402
    AppSetting,
    AwsAccount,
    CloudResource,
    CostRecord,
    ResourceMetric,
)
from app.utils import utcnow  # noqa: E402

SAMPLE_ACCOUNT_NAME = "SAMPLE ACCOUNT (offline demo)"
SAMPLE_ACCOUNT_NUMBER = "000000000000"
SAMPLE_PREFIX = "i-sample"


def ensure_account() -> AwsAccount:
    account = db.session.query(AwsAccount).filter_by(aws_account_number=SAMPLE_ACCOUNT_NUMBER).first()
    if account is None:
        account = AwsAccount(
            account_name=SAMPLE_ACCOUNT_NAME,
            aws_account_number=SAMPLE_ACCOUNT_NUMBER,
            default_region="us-east-1",
            connection_status="PENDING",
        )
        db.session.add(account)
        db.session.commit()
    return account


def _make_instance(account: AwsAccount, suffix: str, name: str, itype: str,
                   state: str, region: str = "us-east-1") -> CloudResource:
    resource = CloudResource(
        account_id=account.account_id,
        provider="AWS",
        cloud_resource_id=f"{SAMPLE_PREFIX}-{suffix}",
        resource_type="EC2",
        resource_name=f"[SAMPLE] {name}",
        region=region,
        instance_type=itype,
        operating_system="Linux",
        resource_state=state,
        vcpu_count=2 if itype.endswith("large") else 1,
        memory_gb=4.0,
        first_seen_at=utcnow() - timedelta(days=30),
        last_seen_at=utcnow(),
    )
    db.session.add(resource)
    db.session.flush()
    return resource


def insert_samples() -> None:
    random.seed(42)
    account = ensure_account()
    AppSetting.set("sample_data", "true", "SAMPLE demo data present (seed_data.py)")

    # idempotent: (re)create each sample instance only when missing
    specs = [
        ("idle", "idle-web-01", "t3.micro", "RUNNING",
         dict(cpu_base=2.5, cpu_var=1.2, mem_base=6.0, mem_var=1.5, days=14)),
        ("under", "reporting-02", "t3.medium", "RUNNING",
         dict(cpu_base=12.0, cpu_var=4.0, mem_base=30.0, mem_var=5.0, days=14)),
        ("active", "app-server-03", "m5.large", "RUNNING",
         dict(cpu_base=55.0, cpu_var=12.0, mem_base=62.0, mem_var=8.0, days=14, spikes=True)),
        ("stopped", "batch-worker-04", "t3.small", "STOPPED", None),
    ]
    for suffix, name, itype, state, metric_kwargs in specs:
        cloud_id = f"{SAMPLE_PREFIX}-{suffix}"
        existing = db.session.query(CloudResource).filter_by(cloud_resource_id=cloud_id).first()
        if existing is None:
            resource = _make_instance(account, suffix, name, itype, state)
            if metric_kwargs:
                _insert_metrics(resource, **metric_kwargs)
        else:
            print(f"  sample resource '{cloud_id}' already exists - metrics/costs kept")

    # sample costs: refresh (delete SAMPLE rows of this account first)
    db.session.query(CostRecord).filter(
        CostRecord.account_id == account.account_id,
        CostRecord.data_source == "SAMPLE").delete()
    _insert_costs(account, days=35)
    db.session.commit()
    print("SAMPLE data inserted: 4 instances (1 idle, 1 underutilized, 1 active, 1 stopped), "
          "hourly metrics for 14 days, 35 days of sample costs.")
    print("All rows carry data_source='SAMPLE' and names prefixed '[SAMPLE]' - they are NOT live AWS data.")
    print("Next: run idle detection, ML training (python ml_models/train_model.py --all), anomaly detection.")


def _insert_metrics(resource: CloudResource, cpu_base: float, cpu_var: float,
                    mem_base: float, mem_var: float, days: int, spikes: bool = False) -> None:
    now = utcnow().replace(minute=0, second=0, microsecond=0)
    count = days * 24
    for i in range(count):
        hour = (now - timedelta(hours=i)).hour
        day_factor = 0.55 + 0.45 * math.sin((hour - 6) / 24 * 2 * math.pi)  # daytime pattern
        cpu = max(0.1, cpu_base * (0.6 + 0.6 * day_factor) + random.uniform(-cpu_var, cpu_var))
        mem = max(1.0, mem_base + random.uniform(-mem_var, mem_var))
        if spikes and i in (37, 38, 39, 190, 191):  # anomaly spikes
            cpu = min(99.0, cpu + random.uniform(35, 55))
            mem = min(99.0, mem + random.uniform(20, 35))
        db.session.add(ResourceMetric(
            resource_id=resource.resource_id,
            metric_time=now - timedelta(hours=i),
            cpu_utilization_pct=round(cpu, 2),
            memory_utilization_pct=round(mem, 2),
            network_in_bytes=int(max(0, random.gauss(2_000_000, 800_000))),
            network_out_bytes=int(max(0, random.gauss(1_500_000, 600_000))),
            disk_read_bytes=int(max(0, random.gauss(500_000, 200_000))),
            disk_write_bytes=int(max(0, random.gauss(300_000, 120_000))),
            data_source="SAMPLE",
            created_at=utcnow(),
        ))
    db.session.flush()


def _insert_costs(account: AwsAccount, days: int) -> None:
    random.seed(7)
    services = ["Amazon Elastic Compute Cloud", "Amazon CloudWatch", "Amazon S3",
                "Amazon RDS", "AWS CloudTrail"]
    base = {"Amazon Elastic Compute Cloud": 3.2, "Amazon CloudWatch": 0.35,
            "Amazon S3": 0.42, "Amazon RDS": 1.9, "AWS CloudTrail": 0.15}
    today = utcnow().date()
    for i in range(days):
        day = today - timedelta(days=i)
        for svc in services:
            amount = base[svc] * (1 + random.uniform(-0.15, 0.15))
            if i in (12, 13):  # a spend anomaly
                amount *= 3.5
            db.session.add(CostRecord(
                account_id=account.account_id,
                resource_id=None,
                billing_date=day,
                service_name=svc,
                usage_type=None,
                amount=round(amount, 4),
                currency="USD",
                data_source="SAMPLE",
                created_at=utcnow(),
            ))
    db.session.flush()


def remove_samples() -> None:
    """Delete ONLY rows whose data_source='SAMPLE' (and the sample account)."""
    db.session.query(ResourceMetric).filter(ResourceMetric.data_source == "SAMPLE").delete()
    db.session.query(CostRecord).filter(CostRecord.data_source == "SAMPLE").delete()
    account = db.session.query(AwsAccount).filter_by(aws_account_number=SAMPLE_ACCOUNT_NUMBER).first()
    if account:
        db.session.delete(account)  # cascades to its [SAMPLE] resources
    db.session.commit()
    print("SAMPLE data removed (AWS_CLOUDWATCH / AWS_COST_EXPLORER rows untouched).")


def main() -> int:
    parser = argparse.ArgumentParser(description="Insert / remove SAMPLE demo data")
    parser.add_argument("--remove", action="store_true", help="remove sample data only")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        if args.remove:
            remove_samples()
        else:
            insert_samples()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
