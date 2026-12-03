"""Dashboard: KPIs, utilization charts, cost charts, recent alerts."""
from datetime import timedelta

from flask import Blueprint, jsonify, render_template
from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    AwsAccount,
    CloudResource,
    CostRecord,
    Recommendation,
    ResourceAlert,
    ResourceMetric,
)
from app.security import login_required
from app.services import cost_service, idle_service
from app.utils import utcnow

dash_bp = Blueprint("dashboard", __name__)


def dashboard_kpis() -> dict:
    total = db.session.scalar(select(func.count(CloudResource.resource_id))) or 0
    running = db.session.scalar(
        select(func.count(CloudResource.resource_id)).where(CloudResource.resource_state == "RUNNING")
    ) or 0
    stopped = db.session.scalar(
        select(func.count(CloudResource.resource_id)).where(CloudResource.resource_state == "STOPPED")
    ) or 0

    since = utcnow() - timedelta(days=7)
    row = db.session.execute(
        select(
            func.avg(ResourceMetric.cpu_utilization_pct),
            func.avg(ResourceMetric.memory_utilization_pct),
        ).where(ResourceMetric.metric_time >= since,
                ResourceMetric.data_source.in_(["AWS_CLOUDWATCH", "SAMPLE"]))
    ).one()
    avg_cpu = float(row[0]) if row[0] is not None else None
    avg_mem = float(row[1]) if row[1] is not None else None

    accounts = db.session.scalars(select(AwsAccount)).all()
    connected = next((a for a in accounts if a.connection_status == "CONNECTED"), None)
    primary_account_id = connected.account_id if connected else (accounts[0].account_id if accounts else None)

    idle_waste = idle_service.get_idle_thresholds()
    cost_overview = cost_service.cost_overview(primary_account_id) if primary_account_id else None

    recent_alerts = db.session.scalars(
        select(ResourceAlert).order_by(ResourceAlert.alert_id.desc()).limit(8)
    ).all()

    open_recs = db.session.scalar(
        select(func.count(Recommendation.recommendation_id)).where(
            Recommendation.status.in_(["NEW", "REVIEWED"])
        )
    ) or 0
    approved_recs = db.session.scalar(
        select(func.count(Recommendation.recommendation_id)).where(Recommendation.status == "APPROVED")
    ) or 0

    return {
        "total_instances": total,
        "running_instances": running,
        "stopped_instances": stopped,
        "avg_cpu": avg_cpu,
        "avg_memory": avg_mem,
        "accounts": [a.to_dict() for a in accounts],
        "has_connected_account": connected is not None,
        "has_any_account": bool(accounts),
        "recent_alerts": [a.to_dict() for a in recent_alerts],
        "open_recommendations": open_recs,
        "approved_recommendations": approved_recs,
        "cost": cost_overview,
        "thresholds": idle_waste,
        "last_updated": utcnow(),
    }


@dash_bp.route("/")
@login_required
def index():
    return render_template("dashboard.html", k=dashboard_kpis())


@dash_bp.route("/api/dashboard/charts")
@login_required
def charts():
    """Chart data: utilization by resource (last 24h avg) + daily costs."""
    since = utcnow() - timedelta(hours=24)
    rows = db.session.execute(
        select(
            CloudResource.resource_id,
            CloudResource.resource_name,
            CloudResource.cloud_resource_id,
            func.avg(ResourceMetric.cpu_utilization_pct),
            func.avg(ResourceMetric.memory_utilization_pct),
        )
        .join(ResourceMetric, ResourceMetric.resource_id == CloudResource.resource_id)
        .where(ResourceMetric.metric_time >= since,
               ResourceMetric.data_source.in_(["AWS_CLOUDWATCH", "SAMPLE"]))
        .group_by(CloudResource.resource_id, CloudResource.resource_name, CloudResource.cloud_resource_id)
        .order_by(func.avg(ResourceMetric.cpu_utilization_pct))
        .limit(20)
    ).all()
    utilization = [
        {
            "label": (name or cid)[:22],
            "cpu": round(float(cpu), 2) if cpu is not None else 0,
            "memory": round(float(mem), 2) if mem is not None else 0,
        }
        for (_, name, cid, cpu, mem) in rows
    ]

    account_id = request_account_id()
    frame = cost_service.load_cost_frame(account_id, days=30)
    daily = cost_service.daily_totals(frame)
    services = cost_service.service_breakdown(frame)

    return jsonify(ok=True, utilization=utilization, daily_costs=daily, services=services)


def request_account_id() -> int | None:
    from flask import request

    try:
        return int(request.args.get("account_id")) if request.args.get("account_id") else None
    except (TypeError, ValueError):
        return None
