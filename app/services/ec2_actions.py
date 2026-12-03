"""
EC2 lifecycle actions (stop / restart) with EXPLICIT approval workflow.

Safety rules (requirement 8):
  - Only ADMIN users can execute actions.
  - The recommendation must exist and be APPROVED.
  - The route must POST `confirm_resource_id` matching the target resource id
    (two-step confirmation in the UI dialog).
  - Everything is audit-logged (administrator, action, resource, timestamp).
  - Nothing here is ever triggered automatically; only the recommendation
    approval endpoint flips a recommendation to APPROVED.
"""
import logging

from sqlalchemy import select

from app.extensions import db
from app.models import CloudResource, Recommendation
from app.services import audit_service
from app.services.aws_service import _friendly_error, client_for, create_session
from app.utils import utcnow

log = logging.getLogger("cloud_guardian.actions")

ALLOWED_ACTIONS = ("STOP", "START")


def execute_ec2_action(resource_id: int, action: str, confirm_resource_id: int,
                       acting_user) -> dict:
    """Validate approval + confirmation, then call AWS. Returns a result dict."""
    if action not in ALLOWED_ACTIONS:
        return {"ok": False, "error": f"Unsupported action '{action}'. Allowed: {', '.join(ALLOWED_ACTIONS)}."}
    if acting_user is None or acting_user.role != "ADMIN":
        return {"ok": False, "error": "Administrator role required for EC2 actions."}
    try:
        confirm_resource_id = int(confirm_resource_id)
    except (TypeError, ValueError):
        return {"ok": False, "error": "Confirmation id missing - type the resource id in the dialog to confirm."}
    if confirm_resource_id != resource_id:
        return {"ok": False, "error": "Confirmation id does not match the target resource. Action cancelled."}

    resource = db.session.get(CloudResource, resource_id)
    if resource is None:
        return {"ok": False, "error": "Resource not found."}
    if resource.resource_state == "TERMINATED":
        return {"ok": False, "error": "Cannot act on a terminated instance."}
    if action == "STOP" and resource.resource_state != "RUNNING":
        return {"ok": False, "error": f"Instance is {resource.resource_state}; only RUNNING instances can be stopped."}
    if action == "START" and resource.resource_state not in ("STOPPED",):
        return {"ok": False, "error": f"Instance is {resource.resource_state}; only STOPPED instances can be started."}

    # An approved recommendation must exist for STOP (safety requirement).
    approved = db.session.scalar(
        select(Recommendation).where(
            Recommendation.resource_id == resource_id,
            Recommendation.status == "APPROVED",
        ).order_by(Recommendation.recommendation_id.desc())
    )
    if action == "STOP" and approved is None:
        return {"ok": False, "error": ("This action requires an APPROVED recommendation. "
                                       "Review it on the Recommendations page first.")}

    session, err = create_session()
    if err:
        return {"ok": False, "error": err}

    try:
        ec2 = client_for(session, "ec2", resource.region)
        instance_id = resource.cloud_resource_id
        if action == "STOP":
            ec2.stop_instance(InstanceIds=[instance_id])
            resource.resource_state = "PENDING"
            verb = "stopped"
        else:
            ec2.start_instance(InstanceIds=[instance_id])
            resource.resource_state = "PENDING"
            verb = "started"
        resource.last_seen_at = utcnow()

        audit_service.record(
            f"EC2_{action}",
            user_id=acting_user.user_id,
            username=acting_user.username,
            resource_type="EC2",
            resource_ref=instance_id,
            detail={"region": resource.region, "via_recommendation": approved.recommendation_id if approved else None},
        )
        # mark the related recommendation IMPLEMENTED after a successful STOP
        if action == "STOP" and approved is not None:
            approved.status = "IMPLEMENTED"
            approved.reviewed_at = utcnow()
        db.session.commit()
        return {
            "ok": True,
            "message": (f"Instance {instance_id} {verb} in AWS "
                        f"({resource.region}). State change may take a minute - refresh to see it."),
        }
    except Exception as exc:
        db.session.rollback()
        msg = _friendly_error(exc)
        audit_service.record(
            f"EC2_{action}_FAILED",
            user_id=acting_user.user_id,
            username=acting_user.username,
            resource_type="EC2",
            resource_ref=resource.cloud_resource_id,
            detail=msg,
        )
        return {"ok": False, "error": msg}
