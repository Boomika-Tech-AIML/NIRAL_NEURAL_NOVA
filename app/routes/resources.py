"""EC2 resource monitoring: searchable/filterable list + per-instance detail."""
from datetime import timedelta

from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import func, or_, select

from app.models import CloudResource, Recommendation, ResourceMetric
from app.security import login_required
from app.services import pricing
from app.utils import parse_int, sanitize_str, utcnow

resources_bp = Blueprint("resources", __name__)


def _filtered_resources(args) -> list[CloudResource]:
    stmt = select(CloudResource).order_by(CloudResource.resource_id.desc())
    q = sanitize_str(args.get("q"), 80)
    region = sanitize_str(args.get("region"), 30)
    state = sanitize_str(args.get("state"), 20)
    itype = sanitize_str(args.get("type"), 60)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(
            CloudResource.cloud_resource_id.ilike(like),
            CloudResource.resource_name.ilike(like),
            CloudResource.instance_type.ilike(like),
        ))
    if region:
        stmt = stmt.where(CloudResource.region == region)
    if state:
        stmt = stmt.where(CloudResource.resource_state == state)
    if itype:
        stmt = stmt.where(CloudResource.instance_type.ilike(f"%{itype}%"))
    return list(db_session().scalars(stmt).all())


def db_session():
    from app.extensions import db

    return db.session


@resources_bp.route("/resources")
@login_required
def list_page():
    resources = _filtered_resources(request.args)
    regions = [r for (r,) in db_session().execute(
        select(CloudResource.region).distinct().order_by(CloudResource.region)
    ).all()]
    types = [t for (t,) in db_session().execute(
        select(CloudResource.instance_type).distinct()
        .where(CloudResource.instance_type.isnot(None)).order_by(CloudResource.instance_type)
    ).all()]
    return render_template(
        "resources/list.html",
        resources=[r.to_dict() for r in resources],
        regions=regions,
        types=types,
        filters={k: request.args.get(k, "") for k in ("q", "region", "state", "type")},
    )


@resources_bp.route("/api/resources/list")
@login_required
def list_json():
    resources = _filtered_resources(request.args)
    out = []
    for r in resources:
        d = r.to_dict()
        d["hourly_cost_estimate"] = round(pricing.estimate_hourly_cost(r.instance_type, r.vcpu_count), 4)
        d["monthly_cost_estimate"] = round(d["hourly_cost_estimate"] * 720, 2)
        out.append(d)
    return jsonify(ok=True, count=len(out), resources=out)


@resources_bp.route("/resources/<int:resource_id>")
@login_required
def detail_page(resource_id: int):
    resource = db_session().get(CloudResource, resource_id)
    if resource is None:
        return render_template("errors/404.html"), 404
    recs = db_session().scalars(
        select(Recommendation).where(Recommendation.resource_id == resource_id)
        .order_by(Recommendation.recommendation_id.desc()).limit(10)
    ).all()
    hourly = pricing.estimate_hourly_cost(resource.instance_type, resource.vcpu_count)
    return render_template(
        "resources/detail.html",
        r=resource.to_dict(),
        recs=[x.to_dict() for x in recs],
        hourly_cost_estimate=hourly,
        monthly_cost_estimate=round(hourly * 720, 2),
    )


@resources_bp.route("/api/resources/<int:resource_id>/metrics")
@login_required
def metrics(resource_id: int):
    hours = parse_int(request.args.get("hours"), 72) or 72
    hours = max(6, min(hours, 30 * 24))
    since = utcnow() - timedelta(hours=hours)
    rows = db_session().execute(
        select(
            ResourceMetric.metric_time,
            ResourceMetric.cpu_utilization_pct,
            ResourceMetric.memory_utilization_pct,
            ResourceMetric.network_in_bytes,
            ResourceMetric.network_out_bytes,
            ResourceMetric.disk_read_bytes,
            ResourceMetric.disk_write_bytes,
        ).where(
            ResourceMetric.resource_id == resource_id,
            ResourceMetric.metric_time >= since,
            ResourceMetric.data_source.in_(["AWS_CLOUDWATCH", "SAMPLE"]),
        ).order_by(ResourceMetric.metric_time)
    ).all()
    series = {
        "times": [r[0].isoformat(sep=" ", timespec="minutes") for r in rows],
        "cpu": [float(r[1]) if r[1] is not None else None for r in rows],
        "memory": [float(r[2]) if r[2] is not None else None for r in rows],
        "net_in": [r[3] or 0 for r in rows],
        "net_out": [r[4] or 0 for r in rows],
        "disk_read": [r[5] or 0 for r in rows],
        "disk_write": [r[6] or 0 for r in rows],
    }
    cpu_vals = [v for v in series["cpu"] if v is not None]
    mem_vals = [v for v in series["memory"] if v is not None]
    sources = db_session().execute(
        select(ResourceMetric.data_source).where(
            ResourceMetric.resource_id == resource_id,
            ResourceMetric.metric_time >= since,
            ResourceMetric.data_source.in_(["AWS_CLOUDWATCH", "SAMPLE"]),
        ).distinct()
    ).scalars().all()
    stats = {
        "cpu_avg": round(sum(cpu_vals) / len(cpu_vals), 2) if cpu_vals else None,
        "cpu_max": round(max(cpu_vals), 2) if cpu_vals else None,
        "memory_avg": round(sum(mem_vals) / len(mem_vals), 2) if mem_vals else None,
        "memory_max": round(max(mem_vals), 2) if mem_vals else None,
        "has_memory_metrics": bool(mem_vals),
        "datapoints": len(rows),
        "source": "AWS_CLOUDWATCH" if "AWS_CLOUDWATCH" in sources else
                  ("SAMPLE" if sources else None),
    }
    return jsonify(ok=True, stats=stats, series=series)
