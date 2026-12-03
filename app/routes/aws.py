"""AWS connection settings: connect account, choose regions, sync, status."""
import logging

from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select

from app.extensions import db
from app.models import AwsAccount
from app.security import admin_required, login_required
from app.services import aws_service, audit_service, settings_service
from app.utils import sanitize_str, utcnow

log = logging.getLogger("cloud_guardian.routes.aws")
aws_bp = Blueprint("aws", __name__)


@aws_bp.route("/aws")
@login_required
def settings_page():
    accounts = db.session.scalars(select(AwsAccount).order_by(AwsAccount.account_id)).all()
    selected_regions = settings_service.get_sync_regions(
        accounts[0].default_region if accounts else "us-east-1"
    )
    return render_template(
        "aws_settings.html",
        accounts=[a.to_dict() for a in accounts],
        selected_regions=selected_regions,
    )


@aws_bp.route("/api/aws/test", methods=["POST"])
@admin_required
def test_connection():
    result = aws_service.test_connection()
    audit_service.record_for_current_user("AWS_TEST_CONNECTION", resource_type="AWS_ACCOUNT",
                                          detail={k: result.get(k) for k in ("connected", "account_number", "region")})
    return jsonify(ok=result["connected"], **result)


@aws_bp.route("/api/aws/connect", methods=["POST"])
@admin_required
def connect_account():
    """Create or refresh the aws_accounts row. Verifies credentials via STS."""
    data = request.get_json(silent=True) or request.form
    account_name = sanitize_str(data.get("account_name"), 100) or "My AWS Account"
    region = sanitize_str(data.get("default_region"), 30) or "us-east-1"

    result = aws_service.test_connection()
    if not result["connected"]:
        audit_service.record_for_current_user("AWS_CONNECT_FAILED", detail={"error": result["error"]})
        return jsonify(ok=False, error=result["error"]), 400

    aws_number = result["account_number"]
    row = db.session.scalar(select(AwsAccount).where(AwsAccount.aws_account_number == aws_number))
    created = False
    if row is None:
        row = AwsAccount(
            account_name=account_name,
            aws_account_number=aws_number,
            default_region=region,
            connection_status="PENDING",
        )
        db.session.add(row)
        created = True
    else:
        row.account_name = account_name
        row.default_region = region
    row.connection_status = "CONNECTED"
    row.last_sync_at = utcnow()
    db.session.commit()

    audit_service.record_for_current_user(
        "AWS_CONNECTED" if created else "AWS_UPDATED",
        resource_type="AWS_ACCOUNT",
        resource_ref=aws_number,
        detail={"region": region, "arn": result.get("arn")},
    )
    return jsonify(ok=True, message=f"Connected to AWS account {aws_number} (region {region}).",
                   account=row.to_dict(), created=created)


@aws_bp.route("/api/aws/regions", methods=["GET"])
@login_required
def list_regions():
    session_, err = aws_service.create_session()
    available = aws_service.list_regions(session_) if session_ else aws_service.COMMON_REGIONS
    accounts = db.session.scalars(select(AwsAccount)).all()
    selected = settings_service.get_sync_regions(
        accounts[0].default_region if accounts else "us-east-1"
    )
    return jsonify(ok=True, available=available, selected=selected, session_error=err)


@aws_bp.route("/api/aws/regions", methods=["POST"])
@admin_required
def update_regions():
    data = request.get_json(silent=True) or request.form
    regions_list = data.get("regions")
    if isinstance(regions_list, str):
        regions_list = [r for r in regions_list.split(",") if r.strip()]
    if not regions_list:
        return jsonify(ok=False, error="Select at least one region."), 400
    settings_service.set_sync_regions(regions_list)
    audit_service.record_for_current_user("AWS_REGIONS_UPDATED", detail={"regions": regions_list})
    return jsonify(ok=True, message=f"Sync regions set to: {', '.join(regions_list)}")


@aws_bp.route("/api/aws/sync", methods=["POST"])
@admin_required
def sync():
    """Refresh AWS data: instances, CloudWatch metrics, Cost Explorer."""
    data = request.get_json(silent=True) or request.form or {}
    account_id = data.get("account_id")
    account = None
    if account_id:
        account = db.session.get(AwsAccount, int(account_id))
    if account is None:
        account = db.session.scalar(select(AwsAccount).order_by(AwsAccount.account_id).limit(1))
    if account is None:
        return jsonify(ok=False, error="No AWS account connected yet. Connect your account first."), 400

    summary = aws_service.sync_account(account)
    audit_service.record_for_current_user(
        "AWS_SYNC",
        resource_type="AWS_ACCOUNT",
        resource_ref=account.aws_account_number,
        detail={
            "instances": summary["instances_synced"],
            "metrics_saved": summary["metrics_saved"],
            "cost_days": summary["cost_days"],
            "regions": summary["regions_synced"],
            "errors": summary["errors"],
        },
    )
    return jsonify(
        ok=len(summary["errors"]) == 0,
        message=(f"Sync complete: {summary['instances_synced']} instance record(s), "
                 f"{summary['metrics_saved']} metric row(s), {summary['cost_days']} day(s) of cost data.")
        if not summary["errors"] else "Sync finished with errors - see details.",
        summary=summary,
        account=account.to_dict(),
    )


@aws_bp.route("/api/aws/status")
@login_required
def status():
    accounts = db.session.scalars(select(AwsAccount)).all()
    cfg = {
        "credential_source": (
            "environment (.env keys)" if aws_service.current_config("AWS_ACCESS_KEY_ID")
            else ("named profile: " + aws_service.current_config("AWS_PROFILE") if aws_service.current_config("AWS_PROFILE")
                  else "default AWS credential chain (~/.aws/credentials or IAM role)")
        ),
        "default_region": aws_service.current_config("AWS_DEFAULT_REGION"),
    }
    return jsonify(ok=True, accounts=[a.to_dict() for a in accounts], config=cfg)


@aws_bp.route("/api/aws/accounts/<int:account_id>/disconnect", methods=["POST"])
@admin_required
def disconnect(account_id: int):
    account = db.session.get(AwsAccount, account_id)
    if account is None:
        return jsonify(ok=False, error="Account not found."), 404
    account.connection_status = "DISCONNECTED"
    db.session.commit()
    audit_service.record_for_current_user("AWS_DISCONNECTED", resource_type="AWS_ACCOUNT",
                                          resource_ref=account.aws_account_number)
    return jsonify(ok=True, message=f"Account {account.account_name} marked disconnected (data retained).",
                   account=account.to_dict())
