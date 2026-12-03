"""
Cost optimization & forecasting service.

- Aggregates actual billing data (cost_records, source = AWS_COST_EXPLORER)
  by day / week / month / service / resource.
- Idle-resource waste and potential savings are clearly labelled ESTIMATES
  (hourly cost x 720 from the reference pricing table).
- Future cost forecast uses Random Forest regression on the daily total
  spend series (requires >= 14 days of history; otherwise refuses honestly).
- Budget monitoring + COST_THRESHOLD alerts.
"""
import logging
from datetime import date, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import select

from flask import current_app

from app.extensions import db
from app.models import (
    CloudResource,
    CostRecord,
    MlPrediction,
    Recommendation,
    ResourceAlert,
    ResourceMetric,
)
from app.services import pricing
from app.services.settings_service import get_budget_monthly, get_idle_thresholds
from app.services.notification_service import dispatch_alert_notifications
from app.utils import utcnow

log = logging.getLogger("cloud_guardian.cost")

COST_FORECAST_MODEL = "RandomForestRegressor"


# ---------------------------------------------------------------------------
# Aggregations (actual billing data)
# ---------------------------------------------------------------------------
def _base_query(account_id: int | None, days: int | None = None):
    stmt = select(CostRecord.billing_date, CostRecord.service_name,
                  CostRecord.amount, CostRecord.currency, CostRecord.resource_id,
                  CostRecord.data_source)
    if account_id:
        stmt = stmt.where(CostRecord.account_id == account_id)
    if days:
        stmt = stmt.where(CostRecord.billing_date >= date.today() - timedelta(days=days - 1))
    return stmt


def load_cost_frame(account_id: int | None = None, days: int | None = None) -> pd.DataFrame:
    rows = db.session.execute(_base_query(account_id, days)).all()
    if not rows:
        return pd.DataFrame(columns=["billing_date", "service_name", "amount", "currency", "resource_id", "data_source"])
    return pd.DataFrame(rows, columns=["billing_date", "service_name", "amount", "currency", "resource_id", "data_source"])


def daily_totals(frame: pd.DataFrame) -> dict:
    if frame.empty:
        return {"dates": [], "values": []}
    g = frame.groupby("billing_date")["amount"].sum().sort_index()
    return {"dates": [d.isoformat() for d in g.index], "values": [round(float(v), 2) for v in g.values]}


def weekly_totals(frame: pd.DataFrame) -> dict:
    if frame.empty:
        return {"labels": [], "values": []}
    df = frame.copy()
    df["week"] = df["billing_date"].map(lambda d: f"{d.isocalendar().year}-W{d.isocalendar().week:02d}")
    g = df.groupby("week")["amount"].sum().sort_index()
    return {"labels": list(g.index), "values": [round(float(v), 2) for v in g.values]}


def monthly_totals(frame: pd.DataFrame) -> dict:
    if frame.empty:
        return {"labels": [], "values": []}
    df = frame.copy()
    df["month"] = df["billing_date"].map(lambda d: f"{d.year}-{d.month:02d}")
    g = df.groupby("month")["amount"].sum().sort_index()
    return {"labels": list(g.index), "values": [round(float(v), 2) for v in g.values]}


def service_breakdown(frame: pd.DataFrame, days: int = 30) -> dict:
    if frame.empty:
        return {"labels": [], "values": []}
    g = frame.groupby("service_name")["amount"].sum().sort_values(ascending=False)
    return {"labels": list(g.index), "values": [round(float(v), 2) for v in g.values]}


def resource_breakdown(frame: pd.DataFrame, days: int = 7) -> dict:
    if frame.empty:
        return {"labels": [], "values": [], "resource_ids": []}
    f = frame[(frame["data_source"] == "AWS_COST_EXPLORER") & (frame["resource_id"].notna())]
    if f.empty:
        return {"labels": [], "values": [], "resource_ids": []}
    names = {
        r.resource_id: r.display_name
        for r in db.session.scalars(select(CloudResource)).all()
    }
    g = f.groupby("resource_id")["amount"].sum().sort_values(ascending=False)
    return {
        "labels": [names.get(rid, f"Resource {rid}") for rid in g.index],
        "values": [round(float(v), 2) for v in g.values],
        "resource_ids": [int(rid) for rid in g.index],
    }


def month_to_date_cost(account_id: int | None = None) -> float:
    frame = load_cost_frame(account_id)
    if frame.empty:
        return 0.0
    today = date.today()
    mtd = frame[frame["billing_date"].map(lambda d: (d.year, d.month) == (today.year, today.month))]
    return round(float(mtd["amount"].sum()), 2)


def last_30_days_cost(account_id: int | None = None) -> float:
    frame = load_cost_frame(account_id, days=30)
    return round(float(frame["amount"].sum()), 2) if not frame.empty else 0.0


def currency_of(frame: pd.DataFrame) -> str:
    if frame.empty:
        return "USD"
    for c in frame["currency"].unique():
        if c:
            return c
    return "USD"


# ---------------------------------------------------------------------------
# Estimated idle waste / potential savings (ESTIMATE, not billing)
# ---------------------------------------------------------------------------
def idle_waste_estimate(account_id: int | None = None) -> dict:
    """Uses idle_service classification results; returns estimated figures."""
    from app.services.idle_service import classify_resource

    stmt = select(CloudResource).where(CloudResource.resource_state != "TERMINATED")
    if account_id:
        stmt = stmt.where(CloudResource.account_id == account_id)
    resources = db.session.scalars(stmt).all()
    idle_items, under_items = [], []
    for res in resources:
        item = classify_resource(res)
        if item["classification"] == "IDLE":
            idle_items.append(item)
        elif item["classification"] == "UNDERUTILIZED":
            under_items.append(item)
    return {
        "idle_count": len(idle_items),
        "underutilized_count": len(under_items),
        "idle_monthly_waste": round(sum(i["monthly_cost_estimate"] for i in idle_items), 2),
        "under_monthly_saving": round(sum(i["estimated_monthly_saving"] for i in under_items), 2),
        "idle_items": [
            {"resource_id": i["resource_id"], "name": i["name"],
             "instance_type": i["instance_type"], "region": i["region"],
             "monthly_cost_estimate": i["monthly_cost_estimate"]}
            for i in idle_items
        ],
    }


def potential_savings(account_id: int | None = None) -> dict:
    """Estimated potential savings from OPEN recommendations + implemented history."""
    stmt = select(Recommendation).where(Recommendation.status.in_(["NEW", "REVIEWED", "APPROVED"]))
    if account_id:
        stmt = stmt.where(Recommendation.account_id == account_id)
    recs = db.session.scalars(stmt).all()
    potential = round(sum(float(r.estimated_monthly_saving or 0) for r in recs), 2)

    stmt2 = select(Recommendation).where(Recommendation.status == "IMPLEMENTED")
    if account_id:
        stmt2 = stmt2.where(Recommendation.account_id == account_id)
    implemented = db.session.scalars(stmt2).all()
    implemented_value = round(sum(float(r.estimated_monthly_saving or 0) for r in implemented), 2)
    return {
        "potential_monthly": potential,
        "implemented_monthly_estimate": implemented_value,
        "by_status": {
            status: round(sum(float(r.estimated_monthly_saving or 0) for r in recs
                              if r.status == status), 2)
            for status in ("NEW", "REVIEWED", "APPROVED", "IMPLEMENTED")
        },
        "open_count": len(recs),
        "implemented_count": len(implemented),
    }


def right_sizing_candidates(account_id: int | None = None) -> list[dict]:
    """Instances below right-sizing thresholds over the last 14 days."""
    from app.services.idle_service import classify_resource

    stmt = select(CloudResource).where(CloudResource.resource_state == "RUNNING")
    if account_id:
        stmt = stmt.where(CloudResource.account_id == account_id)
    out = []
    for res in db.session.scalars(stmt).all():
        item = classify_resource(res)
        if item["classification"] == "UNDERUTILIZED":
            from app.services.pricing import suggest_downsize

            out.append({
                "resource_id": res.resource_id,
                "name": res.display_name,
                "instance_type": res.instance_type,
                "suggested_type": suggest_downsize(res.instance_type),
                "avg_cpu": item["avg_cpu"],
                "avg_memory": item["avg_memory"],
                "monthly_cost_estimate": item["monthly_cost_estimate"],
                "estimated_monthly_saving": item["estimated_monthly_saving"],
            })
    return out


# ---------------------------------------------------------------------------
# Cost forecast (Random Forest on daily totals)
# ---------------------------------------------------------------------------
def forecast_costs(account_id: int | None = None, horizon_days: int = 14,
                   trained_by: str | None = None) -> dict:
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.metrics import mean_absolute_error

    frame = load_cost_frame(account_id, days=90)
    if frame.empty:
        return {"ok": False, "status": "INSUFFICIENT_DATA",
                "message": "No billing data stored yet. Connect AWS and sync Cost Explorer data first."}
    daily = frame.groupby("billing_date")["amount"].sum().sort_index()
    if len(daily) < 14:
        return {"ok": False, "status": "INSUFFICIENT_DATA",
                "message": f"Only {len(daily)} day(s) of billing history; at least 14 days are required for forecasting."}

    series = daily.astype(float)
    # features: day index trend, day of week, lag1, lag2, 7-day rolling mean
    df = pd.DataFrame({"value": series.values},
                      index=pd.DatetimeIndex([pd.Timestamp(d) for d in series.index]))
    df["t"] = np.arange(len(df))
    df["dow"] = df.index.dayofweek
    df["lag1"] = df["value"].shift(1)
    df["lag2"] = df["value"].shift(2)
    df["roll7"] = df["value"].shift(1).rolling(7, min_periods=3).mean()
    df = df.dropna()
    if len(df) < 14:
        return {"ok": False, "status": "INSUFFICIENT_DATA",
                "message": "Not enough consecutive daily cost datapoints for forecasting."}

    feature_cols = ["t", "dow", "lag1", "lag2", "roll7"]
    split = max(len(df) - 7, 1)  # hold out last week for evaluation
    X_train, y_train = df[feature_cols].iloc[:split], df["value"].iloc[:split]
    X_test, y_test = df[feature_cols].iloc[split:], df["value"].iloc[split:]

    model = RandomForestRegressor(n_estimators=200, max_depth=10, random_state=42)
    model.fit(X_train, y_train)
    mae = None
    if len(X_test) > 0:
        mae = float(mean_absolute_error(y_test, model.predict(X_test)))

    # recursive forecast
    work = df.copy()
    future_dates, future_values = [], []
    last_day = pd.Timestamp(series.index[-1])
    for i in range(horizon_days):
        t = int(work["t"].iloc[-1]) + 1
        nxt = last_day + pd.Timedelta(days=i + 1)
        feats = {
            "t": t,
            "dow": nxt.dayofweek,
            "lag1": float(work["value"].iloc[-1]),
            "lag2": float(work["value"].iloc[-2]),
            "roll7": float(work["value"].iloc[-7:].mean()),
        }
        pred = float(model.predict(pd.DataFrame([feats]))[0])
        pred = max(0.0, pred)
        future_dates.append(nxt.date().isoformat())
        future_values.append(round(pred, 2))
        work.loc[nxt] = {"t": t, "dow": nxt.dayofweek, "value": pred,
                         "lag1": feats["lag1"], "lag2": feats["lag2"], "roll7": feats["roll7"]}

    # persist the forecast in ml_predictions (COST_FORECAST type)
    account_id_value = account_id
    if account_id_value is None:
        first_cost = db.session.scalar(
            select(CostRecord.account_id).order_by(CostRecord.account_id).limit(1)
        )
        account_id_value = first_cost
    if account_id_value:
        db.session.add(
            MlPrediction(
                account_id=account_id_value,
                resource_id=None,
                prediction_type="COST_FORECAST",
                predicted_label=f"NEXT_{horizon_days}D_TOTAL",
                predicted_value=round(sum(future_values), 2),
                confidence_score=None,
                model_name=COST_FORECAST_MODEL,
                model_version="v1",
                evaluation_window_start=pd.Timestamp(series.index[0]).to_pydatetime(),
                evaluation_window_end=pd.Timestamp(series.index[-1]).to_pydatetime(),
                prediction_time=utcnow(),
                explanation=(f"Random Forest forecast of daily AWS spend for the next "
                             f"{horizon_days} days. MAE (7-day hold-out): "
                             + (f"{mae:.2f} USD" if mae is not None else "n/a")),
            )
        )
    db.session.commit()

    return {
        "ok": True,
        "status": "SUCCESS",
        "model": f"{COST_FORECAST_MODEL} (v1)",
        "history": {"dates": [d.isoformat() for d in series.index], "values": [round(float(v), 2) for v in series.values]},
        "forecast": {"dates": future_dates, "values": future_values},
        "forecast_total": round(sum(future_values), 2),
        "mae": round(mae, 2) if mae is not None else None,
        "train_days": int(len(df)),
        "currency": currency_of(frame),
    }


# ---------------------------------------------------------------------------
# Budget monitoring
# ---------------------------------------------------------------------------
def check_budget(account_id: int | None = None) -> dict:
    budget = get_budget_monthly()
    mtd = month_to_date_cost(account_id)
    status = {
        "budget_monthly": budget,
        "month_to_date": mtd,
        "configured": budget > 0,
        "percent_used": round(mtd / budget * 100, 1) if budget > 0 else None,
        "alerts": [],
    }
    if budget > 0:
        accounts = _account_ids(account_id)
        for aid in accounts:
            if mtd >= budget:
                status["alerts"].append(("CRITICAL", f"Monthly AWS budget exceeded: {mtd:.2f} USD spent of {budget:.2f} USD budget."))
                _upsert_budget_alert(aid, mtd, budget, "CRITICAL", "exceeded")
            elif mtd >= budget * 0.8:
                status["alerts"].append(("HIGH", f"AWS spend at {status['percent_used']}% of the monthly budget ({mtd:.2f} of {budget:.2f} USD)."))
                _upsert_budget_alert(aid, mtd, budget, "HIGH", "80% reached")
    return status


def _account_ids(account_id: int | None) -> list[int]:
    from app.models import AwsAccount

    stmt = select(AwsAccount.account_id)
    if account_id:
        stmt = stmt.where(AwsAccount.account_id == account_id)
    return list(db.session.scalars(stmt).all())


def _upsert_budget_alert(account_id: int, spent: float, budget: float,
                         severity: str, label: str) -> None:
    """Create one open COST_THRESHOLD alert per account per month (dedupe)."""
    month_key = f"{date.today():%Y-%m}"
    existing = db.session.scalar(
        select(ResourceAlert).where(
            ResourceAlert.account_id == account_id,
            ResourceAlert.alert_type == "COST_THRESHOLD",
            ResourceAlert.status == "OPEN",
            ResourceAlert.alert_message.like(f"%[{month_key}]%"),
        )
    )
    if existing:
        return
    alert = ResourceAlert(
        account_id=account_id,
        resource_id=None,
        prediction_id=None,
        alert_type="COST_THRESHOLD",
        severity=severity,
        alert_title=f"Budget {label}: monthly AWS spend at {spent:.2f} USD",
        alert_message=(f"[{month_key}] Month-to-date AWS spend {spent:.2f} USD is "
                       f"{label} versus the configured monthly budget of {budget:.2f} USD. "
                       "Review idle resources and recommendations."),
        status="OPEN",
        detected_at=utcnow(),
    )
    db.session.add(alert)
    db.session.flush()
    dispatch_alert_notifications(alert)
    db.session.commit()


# ---------------------------------------------------------------------------
# Overview for dashboard / cost page
# ---------------------------------------------------------------------------
def cost_overview(account_id: int | None = None) -> dict:
    frame = load_cost_frame(account_id, days=90)
    overview = {
        "has_billing_data": not frame.empty,
        "currency": currency_of(frame),
        "mtd_cost": month_to_date_cost(account_id),
        "last_30d_cost": last_30_days_cost(account_id),
        "daily": daily_totals(frame[frame["billing_date"] >= date.today() - timedelta(days=30)]) if not frame.empty else {"dates": [], "values": []},
        "weekly": weekly_totals(frame) if not frame.empty else {"labels": [], "values": []},
        "monthly": monthly_totals(frame) if not frame.empty else {"labels": [], "values": []},
        "services": service_breakdown(frame) if not frame.empty else {"labels": [], "values": []},
        "resources": resource_breakdown(frame) if not frame.empty else {"labels": [], "values": [], "resource_ids": []},
    }
    overview["budget"] = check_budget(account_id)
    overview["idle"] = idle_waste_estimate(account_id)
    overview["savings"] = potential_savings(account_id)
    return overview
