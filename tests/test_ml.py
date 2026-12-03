"""ML service tests: RandomForest training/prediction + IsolationForest."""
import numpy as np


def test_usage_model_trains_and_predicts(db, sample_data, app):
    """RF trains on 120 idle datapoints and predicts 24h usage."""
    from app.services import ml_service

    rid = sample_data["resource_id"]
    train = ml_service.train_usage_model(rid, trained_by="pytest")
    assert train["ok"] is True
    assert train["detail"]["cpu"]["status"] == "SUCCESS"
    assert train["detail"]["cpu"]["mae"] >= 0

    prediction = ml_service.predict_usage(rid, horizon_hours=24)
    assert prediction["ok"] is True
    cpu = prediction["predictions"]["cpu"]
    assert cpu["status"] == "SUCCESS"
    assert len(cpu["series"]["values"]) == 24
    # idle fixture => predicted average must be low
    assert cpu["predicted_avg"] < 10
    assert cpu["label"] in ("UNDERUTILIZED_RISK", "ACTIVE")
    mem = prediction["predictions"]["memory"]
    assert mem["status"] == "SUCCESS"


def test_insufficient_data_is_refused(db, sample_data, app):
    """A resource with < 50 samples must be reported INSUFFICIENT_DATA, never trained."""
    from datetime import timedelta

    from sqlalchemy import select

    from app.models import AwsAccount, CloudResource, ModelTrainingRun, ResourceMetric

    from app.utils import utcnow

    from app.services import ml_service

    account = db.session.get(AwsAccount, sample_data["account_id"])
    res = CloudResource(
        account_id=account.account_id, provider="AWS", resource_type="EC2",
        cloud_resource_id="i-pytest-tiny", resource_name="[pytest] tiny-history",
        region="us-east-1", instance_type="t3.micro", resource_state="RUNNING",
    )
    db.session.add(res)
    db.session.flush()
    now = utcnow()
    for i in range(10):  # far below ML_MIN_TRAINING_SAMPLES (50)
        db.session.add(ResourceMetric(
            resource_id=res.resource_id, metric_time=now - timedelta(hours=i),
            cpu_utilization_pct=3.0, memory_utilization_pct=5.0,
            data_source="AWS_CLOUDWATCH", created_at=utcnow()))
    db.session.commit()

    result = ml_service.train_usage_model(res.resource_id, trained_by="pytest")
    assert result["ok"] is False
    run = db.session.scalars(
        select(ModelTrainingRun).where(ModelTrainingRun.resource_id == res.resource_id)
        .order_by(ModelTrainingRun.run_id.desc()).limit(1)
    ).first()
    assert run is not None and run.status == "INSUFFICIENT_DATA"


def test_prediction_requires_trained_model(db, sample_data, app):
    from datetime import timedelta

    from app.models import AwsAccount, CloudResource

    from app.services import ml_service

    account = db.session.get(AwsAccount, sample_data["account_id"])
    res = CloudResource(
        account_id=account.account_id, provider="AWS", resource_type="EC2",
        cloud_resource_id="i-pytest-untrained", resource_name="[pytest] untrained",
        region="us-east-1", instance_type="t3.micro", resource_state="RUNNING",
    )
    db.session.add(res)
    db.session.commit()
    result = ml_service.predict_usage(res.resource_id, horizon_hours=24)
    assert result["ok"] is False
    assert result["predictions"]["cpu"]["status"] == "NOT_TRAINED"


def test_anomaly_detection_flags_spikes(db, sample_data, app):
    """IsolationForest must flag the inserted CPU spikes on the active fixture."""
    from datetime import timedelta

    from app.models import AwsAccount, CloudResource, ResourceMetric

    from app.utils import utcnow

    from app.services import ml_service

    account = db.session.get(AwsAccount, sample_data["account_id"])
    res = CloudResource(
        account_id=account.account_id, provider="AWS", resource_type="EC2",
        cloud_resource_id="i-pytest-anomaly", resource_name="[pytest] anomaly-host",
        region="us-east-1", instance_type="t3.micro", resource_state="RUNNING",
    )
    db.session.add(res)
    db.session.flush()
    rng = np.random.default_rng(7)
    now = utcnow().replace(minute=0, second=0, microsecond=0)
    for i in range(200):
        cpu = 20 + rng.normal(0, 3)          # stable baseline
        if i in (10, 11, 12, 100, 101):       # obvious spikes
            cpu = 85 + rng.normal(0, 2)
        db.session.add(ResourceMetric(
            resource_id=res.resource_id,
            metric_time=now - timedelta(hours=i),
            cpu_utilization_pct=round(max(0.5, cpu), 2),
            memory_utilization_pct=round(40 + rng.normal(0, 2), 2),
            network_in_bytes=int(2_000_000 + rng.normal(0, 200_000)),
            network_out_bytes=int(1_000_000 + rng.normal(0, 150_000)),
            data_source="AWS_CLOUDWATCH", created_at=utcnow(),
        ))
    db.session.commit()

    result = ml_service.detect_resource_anomalies(res.resource_id, trained_by="pytest")
    assert result["ok"] is True
    assert result["samples"] == 200
    assert len(result["anomalous_points"]) >= 3, "spikes must be detected"
    assert 0.0 <= result["anomaly_rate"] <= 1.0
    # scores of flagged points are in [0,1]
    for point in result["anomalous_points"]:
        assert 0.0 <= point["score"] <= 1.0


def test_spend_anomalies_insufficient_history(db, sample_data, app):
    """Dedicated account with only 20 days of costs => honest refusal (<30)."""
    from datetime import timedelta

    from app.models import AwsAccount, CostRecord

    from app.utils import utcnow

    from app.services import ml_service

    account = AwsAccount(account_name="pytest-spend-short",
                         aws_account_number="220000000001",
                         default_region="us-east-1", connection_status="PENDING")
    db.session.add(account)
    db.session.flush()
    today = utcnow().date()
    for i in range(20):
        db.session.add(CostRecord(account_id=account.account_id, billing_date=today - timedelta(days=i),
                                  service_name="Amazon Elastic Compute Cloud", amount=3.0,
                                  currency="USD", data_source="AWS_COST_EXPLORER",
                                  created_at=utcnow()))
    db.session.commit()
    result = ml_service.detect_spend_anomalies(account.account_id)
    assert result["ok"] is False
    assert result["status"] == "INSUFFICIENT_DATA"


def test_model_status_reports_history(db, sample_data, app):
    from app.services import ml_service

    ml_service.train_usage_model(sample_data["resource_id"], trained_by="pytest")
    status = ml_service.get_model_status()
    assert status["runs"], "training history must be recorded"
    assert status["metric_row_counts"].get(str(sample_data["resource_id"]), 0) >= 100
