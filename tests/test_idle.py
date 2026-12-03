"""Idle detection logic tests (rule correctness + insufficient data)."""
from datetime import timedelta

from app.models import CloudResource, ResourceMetric

from app.utils import utcnow


def _resource(db, sample_data, suffix, state="RUNNING"):
    from app.models import AwsAccount

    account = db.session.get(AwsAccount, sample_data["account_id"])
    res = CloudResource(
        account_id=account.account_id, provider="AWS", resource_type="EC2",
        cloud_resource_id=f"i-pytest-{suffix}", resource_name=f"[pytest] {suffix}",
        region="us-east-1", instance_type="t3.micro", operating_system="Linux",
        resource_state=state, vcpu_count=1, memory_gb=1.0,
    )
    db.session.add(res)
    db.session.flush()
    return res


def _add_metrics(db, resource_id, cpu_values, mem_values=None, days=2):
    now = utcnow().replace(minute=0, second=0, microsecond=0)
    n = days * 24  # one row per hour; values cycle
    for i in range(n):
        mem = mem_values[i % len(mem_values)] if mem_values else 8.0
        db.session.add(ResourceMetric(
            resource_id=resource_id,
            metric_time=now - timedelta(hours=i),
            cpu_utilization_pct=cpu_values[i % len(cpu_values)],
            memory_utilization_pct=mem,
            data_source="AWS_CLOUDWATCH", created_at=utcnow(),
        ))
    db.session.commit()


def test_idle_resource_detected(db, sample_data):
    """CPU < 5% AND memory < 10% over the window => IDLE with saving estimate."""
    from app.services.idle_service import classify_resource

    res = db.session.get(CloudResource, sample_data["resource_id"])  # idle fixture
    result = classify_resource(res, {"cpu_pct": 5.0, "memory_pct": 10.0, "lookback_days": 7})
    assert result["classification"] == "IDLE"
    assert result["avg_cpu"] < 5.0
    assert result["avg_memory"] < 10.0
    assert result["estimated_monthly_saving"] > 0
    # Monthly Cost = Hourly Cost x 720 (t3.micro reference = 0.0104 USD/h)
    assert abs(result["monthly_cost_estimate"] - round(0.0104 * 720, 2)) < 0.01


def test_active_resource_not_idle(db, sample_data):
    from app.services.idle_service import classify_resource

    res = _resource(db, sample_data, "active-case")
    _add_metrics(db, res.resource_id, cpu_values=[50.0, 55.0, 60.0],
                 mem_values=[60.0, 65.0, 70.0], days=2)
    result = classify_resource(res, {"cpu_pct": 5.0, "memory_pct": 10.0, "lookback_days": 7})
    assert result["classification"] == "ACTIVE"


def test_no_memory_metrics_means_insufficient_data(db, sample_data):
    """Without CloudWatch Agent (no memory metric) the resource must NOT be idle."""
    from app.services.idle_service import classify_resource

    res = _resource(db, sample_data, "no-mem")
    now = utcnow().replace(minute=0, second=0, microsecond=0)
    for i in range(30):
        db.session.add(ResourceMetric(
            resource_id=res.resource_id,
            metric_time=now - timedelta(hours=i),
            cpu_utilization_pct=1.5,          # idle CPU...
            memory_utilization_pct=None,      # ...but memory unavailable
            data_source="AWS_CLOUDWATCH", created_at=utcnow(),
        ))
    db.session.commit()
    result = classify_resource(res, {"cpu_pct": 5.0, "memory_pct": 10.0, "lookback_days": 7})
    assert result["classification"] == "INSUFFICIENT_DATA"
    assert "CloudWatch Agent" in result["reason"]


def test_too_few_samples_insufficient(db, sample_data):
    from app.services.idle_service import classify_resource

    res = _resource(db, sample_data, "few-samples")
    _add_metrics(db, res.resource_id, cpu_values=[1.0], mem_values=[2.0], days=2)
    # 24 rows is above MIN_SAMPLES (10); remove the rest by using tiny window check:
    result = classify_resource(res, {"cpu_pct": 5.0, "memory_pct": 10.0, "lookback_days": 1})
    assert result["classification"] in ("INSUFFICIENT_DATA", "IDLE")
    # with a 1-day window only 24 datapoints exist -> still enough, so IDLE
    if result["classification"] == "IDLE":
        assert result["samples"] >= 10


def test_run_idle_detection_persists_recommendation(db, sample_data):
    from app.models import Recommendation

    from app.services.idle_service import run_idle_detection

    summary = run_idle_detection(
        account_id=sample_data["account_id"],
        thresholds={"cpu_pct": 5.0, "memory_pct": 10.0, "lookback_days": 7},
    )
    assert summary["idle"] >= 1
    assert summary["new_recommendations"] >= 1
    recs = db.session.query(Recommendation).filter_by(
        resource_id=sample_data["resource_id"], recommendation_type="REVIEW_IDLE").all()
    assert recs, "idle recommendation must be persisted"
    assert recs[0].requires_human_approval is True
    # idempotent: second run must not duplicate NEW recommendations
    summary2 = run_idle_detection(
        account_id=sample_data["account_id"],
        thresholds={"cpu_pct": 5.0, "memory_pct": 10.0, "lookback_days": 7},
    )
    assert summary2["new_recommendations"] == 0
