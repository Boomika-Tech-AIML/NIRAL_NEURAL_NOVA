"""
Idle & under-utilization detection service.

Detection rule (requirement 4):
  - A resource is IDLE only when BOTH conditions hold over the configured
    historical window:
        average CPU utilization  < idle_cpu_threshold   (default 5%)
        average memory utilization < idle_mem_threshold (default 10%)
  - If the required metrics are unavailable (e.g. no CloudWatch Agent =>
    no memory metric), the resource is classified INSUFFICIENT_DATA and is
    NEVER marked idle.
  - UNDERUTILIZED: above idle thresholds but still low usage
    (CPU < 20% and memory < 40%) - informs right-sizing.

Outputs:
  - classification per resource (IDLE / UNDERUTILIZED / ACTIVE /
    INSUFFICIENT_DATA)
  - estimated monthly cost = hourly cost x 720  (ESTIMATE, not billing)
  - REVIEW_IDLE recommendations + IDLE_RESOURCE alerts
"""
import logging
from datetime import timedelta

from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    CloudResource,
    Recommendation,
    ResourceAlert,
    ResourceMetric,
)
from app.services import pricing
from app.services.settings_service import get_idle_thresholds
from app.services.notification_service import dispatch_alert_notifications
from app.utils import utcnow

log = logging.getLogger("cloud_guardian.idle")

UNDERUTILIZED_CPU_PCT = 20.0
UNDERUTILIZED_MEM_PCT = 40.0
MIN_SAMPLES = 10  # fewer than this many datapoints => insufficient data


def _window_stats(resource_id: int, lookback_days: int) -> dict:
    """Average CPU / memory / network over the lookback window. Reads real
    AWS_CLOUDWATCH rows; SAMPLE rows (seed_data.py demo) are also accepted -
    the UI labels every figure with its source."""
    since = utcnow() - timedelta(days=lookback_days)
    rows = db.session.execute(
        select(
            func.count(ResourceMetric.metric_id),
            func.avg(ResourceMetric.cpu_utilization_pct),
            func.avg(ResourceMetric.memory_utilization_pct),
            func.avg(ResourceMetric.network_in_bytes),
            func.avg(ResourceMetric.network_out_bytes),
            func.max(ResourceMetric.cpu_utilization_pct),
            func.max(ResourceMetric.data_source),
        ).where(
            ResourceMetric.resource_id == resource_id,
            ResourceMetric.metric_time >= since,
            ResourceMetric.data_source.in_(["AWS_CLOUDWATCH", "SAMPLE"]),
        )
    ).one()
    count, avg_cpu, avg_mem, avg_net_in, avg_net_out, max_cpu, max_source = rows
    return {
        "samples": int(count or 0),
        "avg_cpu": float(avg_cpu) if avg_cpu is not None else None,
        "avg_memory": float(avg_mem) if avg_mem is not None else None,
        "avg_network_in": float(avg_net_in) if avg_net_in is not None else None,
        "avg_network_out": float(avg_net_out) if avg_net_out is not None else None,
        "max_cpu": float(max_cpu) if max_cpu is not None else None,
        "data_source": max_source if max_source in ("AWS_CLOUDWATCH", "SAMPLE") else "AWS_CLOUDWATCH",
        "window_start": since,
        "window_end": utcnow(),
    }


def classify_resource(resource: CloudResource, thresholds: dict | None = None) -> dict:
    """Classify one resource. Never returns IDLE without both metrics."""
    thresholds = thresholds or get_idle_thresholds()
    stats = _window_stats(resource.resource_id, thresholds["lookback_days"])
    hourly = pricing.estimate_hourly_cost(resource.instance_type, resource.vcpu_count)

    result = {
        "resource": resource,
        "resource_id": resource.resource_id,
        "name": resource.display_name,
        "cloud_resource_id": resource.cloud_resource_id,
        "instance_type": resource.instance_type,
        "region": resource.region,
        "state": resource.resource_state,
        "samples": stats["samples"],
        "avg_cpu": stats["avg_cpu"],
        "avg_memory": stats["avg_memory"],
        "avg_network_in": stats["avg_network_in"],
        "avg_network_out": stats["avg_network_out"],
        "max_cpu": stats["max_cpu"],
        "data_source": stats["data_source"],
        "lookback_days": thresholds["lookback_days"],
        "hourly_cost_estimate": round(hourly, 4),
        "monthly_cost_estimate": round(hourly * 720, 2),
        "classification": None,
        "reason": "",
        "estimated_monthly_saving": 0.0,
    }

    if resource.resource_state == "TERMINATED":
        result["classification"] = "TERMINATED"
        result["reason"] = "Resource no longer exists in AWS."
        return result

    if stats["samples"] < MIN_SAMPLES:
        result["classification"] = "INSUFFICIENT_DATA"
        result["reason"] = (
            f"Only {stats['samples']} CloudWatch datapoint(s) in the last "
            f"{thresholds['lookback_days']} day(s); at least {MIN_SAMPLES} are required. "
            "Sync AWS data and let metrics accumulate."
        )
        return result

    if stats["avg_cpu"] is None:
        result["classification"] = "INSUFFICIENT_DATA"
        result["reason"] = "CPU metrics are unavailable for this resource."
        return result

    if stats["avg_memory"] is None:
        result["classification"] = "INSUFFICIENT_DATA"
        result["reason"] = (
            "Memory utilization is unavailable. Install and configure the "
            "CloudWatch Agent on the instance (memory metrics are not "
            "published by default)."
        )
        return result

    cpu, mem = stats["avg_cpu"], stats["avg_memory"]
    if cpu < thresholds["cpu_pct"] and mem < thresholds["memory_pct"]:
        result["classification"] = "IDLE"
        result["reason"] = (
            f"Average CPU {cpu:.2f}% < {thresholds['cpu_pct']}% AND average "
            f"memory {mem:.2f}% < {thresholds['memory_pct']}% over the last "
            f"{thresholds['lookback_days']} day(s)."
        )
        result["estimated_monthly_saving"] = round(hourly * 720, 2)
    elif cpu < UNDERUTILIZED_CPU_PCT and mem < UNDERUTILIZED_MEM_PCT:
        result["classification"] = "UNDERUTILIZED"
        result["reason"] = (
            f"Low sustained usage (CPU {cpu:.2f}%, memory {mem:.2f}%) - "
            "candidate for right-sizing."
        )
        result["estimated_monthly_saving"] = round(hourly * 720 * 0.5, 2)
    else:
        result["classification"] = "ACTIVE"
        result["reason"] = (
            f"Normal usage (CPU {cpu:.2f}%, memory {mem:.2f}%)."
        )
    return result


def run_idle_detection(account_id: int | None = None, thresholds: dict | None = None) -> dict:
    """Run detection over all (or one account's) resources, persisting
    recommendations and alerts. Returns the report shown on the page."""
    thresholds = thresholds or get_idle_thresholds()
    query = select(CloudResource).where(CloudResource.resource_state != "TERMINATED")
    if account_id:
        query = query.where(CloudResource.account_id == account_id)
    resources = db.session.scalars(query).all()

    results = [classify_resource(r, thresholds) for r in resources]
    created_recs = 0
    created_alerts = 0

    for item in results:
        resource = item["resource"]
        if item["classification"] == "IDLE":
            created_recs += _upsert_idle_recommendation(resource, item)
            created_alerts += _upsert_idle_alert(resource, item)
        elif item["classification"] == "UNDERUTILIZED":
            created_recs += _upsert_idle_recommendation(resource, item, underutilized=True)

    summary = {
        "thresholds": thresholds,
        "checked": len(results),
        "idle": sum(1 for r in results if r["classification"] == "IDLE"),
        "underutilized": sum(1 for r in results if r["classification"] == "UNDERUTILIZED"),
        "active": sum(1 for r in results if r["classification"] == "ACTIVE"),
        "insufficient": sum(1 for r in results if r["classification"] == "INSUFFICIENT_DATA"),
        "new_recommendations": created_recs,
        "new_alerts": created_alerts,
        "estimated_monthly_waste": round(
            sum(r["estimated_monthly_saving"] for r in results if r["classification"] == "IDLE"), 2
        ),
        "results": sorted(
            results,
            key=lambda r: (r["classification"] != "IDLE", r["classification"] != "UNDERUTILIZED",
                           -(r["estimated_monthly_saving"] or 0)),
        ),
        "run_at": utcnow(),
    }
    db.session.commit()
    return summary


def _upsert_idle_recommendation(resource: CloudResource, item: dict,
                                underutilized: bool = False) -> int:
    """Create a REVIEW_IDLE recommendation (or RIGHTSIZE when merely
    underutilized), de-duplicated per resource/status=NEW."""
    rec_type = "RIGHTSIZE" if underutilized else "REVIEW_IDLE"
    existing = db.session.scalar(
        select(Recommendation).where(
            Recommendation.resource_id == resource.resource_id,
            Recommendation.recommendation_type == rec_type,
            Recommendation.status == "NEW",
        )
    )
    if existing:
        return 0
    if underutilized:
        from app.services.pricing import suggest_downsize

        target = suggest_downsize(resource.instance_type)
        title = f"Right-size underutilized {resource.display_name}"
        description = (
            f"{resource.display_name} ({resource.instance_type}, {resource.region}) "
            f"averages {item['avg_cpu']:.1f}% CPU / {item['avg_memory']:.1f}% memory over "
            f"{item['lookback_days']} day(s). "
            + (f"Suggested smaller instance: {target}. " if target else "")
            + "Verify application requirements before resizing."
        )
    else:
        title = f"Stop or terminate idle instance {resource.display_name}"
        description = (
            f"{resource.display_name} ({resource.instance_type}, {resource.region}) "
            f"is idle: {item['reason']} Estimated waste {item['monthly_cost_estimate']:.2f} "
            "USD/month (estimate: hourly cost x 720, not billing data). Review the "
            "instance, then approve stop/terminate actions in Recommendations."
        )
    rec = Recommendation(
        account_id=resource.account_id,
        resource_id=resource.resource_id,
        prediction_id=None,
        recommendation_type=rec_type,
        title=title[:180],
        description=description,
        estimated_monthly_saving=item["estimated_monthly_saving"],
        currency="USD",
        status="NEW",
        requires_human_approval=True,
    )
    db.session.add(rec)
    return 1


def _upsert_idle_alert(resource: CloudResource, item: dict) -> int:
    from sqlalchemy import select as _select

    existing = db.session.scalar(
        _select(ResourceAlert).where(
            ResourceAlert.resource_id == resource.resource_id,
            ResourceAlert.alert_type == "IDLE_RESOURCE",
            ResourceAlert.status == "OPEN",
        )
    )
    if existing:
        return 0
    alert = ResourceAlert(
        account_id=resource.account_id,
        resource_id=resource.resource_id,
        prediction_id=None,
        alert_type="IDLE_RESOURCE",
        severity="MEDIUM",
        alert_title=f"Idle resource detected: {resource.display_name}",
        alert_message=item["reason"] + f" Estimated monthly waste: {item['monthly_cost_estimate']:.2f} USD (estimated).",
        status="OPEN",
        detected_at=utcnow(),
    )
    db.session.add(alert)
    db.session.flush()
    dispatch_alert_notifications(alert)
    return 1
