"""Cost service tests: aggregation, savings labels, forecast, budget."""
from datetime import timedelta

from app.models import CostRecord

from app.utils import utcnow


def _add_cost(db, account_id, day, service, amount, source="AWS_COST_EXPLORER"):
    db.session.add(CostRecord(
        account_id=account_id, resource_id=None, billing_date=day,
        service_name=service, amount=amount, currency="USD",
        data_source=source, created_at=utcnow(),
    ))


def test_aggregations(db, sample_data):
    from app.services import cost_service

    frame = cost_service.load_cost_frame(sample_data["account_id"], days=90)
    assert not frame.empty
    daily = cost_service.daily_totals(frame)
    assert len(daily["dates"]) >= 20
    assert abs(sum(daily["values"]) - float(frame["amount"].sum())) < 0.01
    weekly = cost_service.weekly_totals(frame)
    monthly = cost_service.monthly_totals(frame)
    assert weekly["values"] and monthly["values"]
    services = cost_service.service_breakdown(frame)
    assert services["labels"]
    assert all(v >= 0 for v in services["values"])


def test_month_to_date_and_currency(db, sample_data):
    from app.services import cost_service

    assert cost_service.month_to_date_cost(sample_data["account_id"]) > 0
    frame = cost_service.load_cost_frame(sample_data["account_id"])
    assert cost_service.currency_of(frame) == "USD"


def test_idle_waste_is_estimate_only(db, sample_data):
    from app.services import cost_service

    waste = cost_service.idle_waste_estimate(sample_data["account_id"])
    assert waste["idle_count"] >= 1
    assert waste["idle_monthly_waste"] > 0
    for item in waste["idle_items"]:
        # t3.micro reference: 0.0104 USD/h * 720
        assert item["monthly_cost_estimate"] == 7.49  # 0.0104*720 = 7.488 -> round 7.49


def test_potential_savings_follows_recommendations(db, sample_data):
    from app.models import Recommendation

    from app.services import cost_service

    savings = cost_service.potential_savings(sample_data["account_id"])
    before = savings["potential_monthly"]
    rec = Recommendation(
        account_id=sample_data["account_id"], resource_id=sample_data["resource_id"],
        recommendation_type="REVIEW_IDLE", title="pytest rec",
        description="pytest", estimated_monthly_saving=12.5, currency="USD",
        status="NEW", requires_human_approval=True,
    )
    db.session.add(rec)
    db.session.commit()
    savings2 = cost_service.potential_savings(sample_data["account_id"])
    assert abs(savings2["potential_monthly"] - (before + 12.5)) < 0.01
    assert "potential_monthly" in savings2  # distinct from realized savings


def _isolated_account(db, tag, days_of_costs):
    """Create a dedicated account (avoids cross-test pollution in the shared
    MySQL database)."""
    from app.models import AwsAccount

    account = AwsAccount(account_name=f"pytest-{tag}",
                         aws_account_number=f"22{abs(hash(tag)) % 10_000_000_000:010d}"[:12],
                         default_region="us-east-1", connection_status="PENDING")
    db.session.add(account)
    db.session.flush()
    base_day = utcnow().date()
    for i in range(days_of_costs):
        _add_cost(db, account.account_id, base_day - timedelta(days=i),
                  "Amazon Elastic Compute Cloud", 3.0)
    db.session.commit()
    return account


def test_forecast_refuses_short_history(db, sample_data):
    from app.services import cost_service

    account = _isolated_account(db, "short-costs", 8)  # below the 14-day minimum
    result = cost_service.forecast_costs(account.account_id, horizon_days=7)
    assert result["ok"] is False
    assert result["status"] == "INSUFFICIENT_DATA"


def test_forecast_with_long_history(db, sample_data):
    """60+ days of costs => forecast succeeds with hold-out MAE."""
    import random

    from app.services import cost_service

    rng = random.Random(11)
    account = _isolated_account(db, "long-costs", 20)
    base_day = utcnow().date()
    for i in range(20, 70):
        _add_cost(db, account.account_id, base_day - timedelta(days=i),
                  "Amazon Elastic Compute Cloud", round(3.0 + rng.uniform(-0.3, 0.3), 4))
    db.session.commit()
    result = cost_service.forecast_costs(account.account_id, horizon_days=14)
    assert result["ok"] is True
    assert len(result["forecast"]["dates"]) == 14
    assert result["forecast_total"] >= 0
    assert result["mae"] is not None
    assert all(v >= 0 for v in result["forecast"]["values"])


def test_budget_check_percent(db, sample_data, app):
    from app.services import cost_service, settings_service

    settings_service.get_settings_row().budget_monthly_usd = 5.0
    db.session.commit()
    status = cost_service.check_budget(sample_data["account_id"])
    assert status["configured"] is True
    assert status["percent_used"] is not None and status["percent_used"] > 0
    settings_service.get_settings_row().budget_monthly_usd = 0
    db.session.commit()


def test_overview_shape(db, sample_data):
    from app.services import cost_service

    overview = cost_service.cost_overview(sample_data["account_id"])
    for key in ("has_billing_data", "mtd_cost", "daily", "weekly", "monthly",
                "services", "resources", "budget", "idle", "savings"):
        assert key in overview
