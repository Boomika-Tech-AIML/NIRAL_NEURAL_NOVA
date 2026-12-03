"""Reports page: generate & download CSV / PDF summaries."""
from flask import Blueprint, jsonify, render_template, send_file
from sqlalchemy import select

from app.extensions import db
from app.models import AuditLog
from app.security import admin_required, login_required
from app.services import report_service

reports_bp = Blueprint("reports", __name__)


@reports_bp.route("/reports")
@login_required
def page():
    history = db.session.scalars(
        select(AuditLog).where(AuditLog.action == "REPORT_GENERATED")
        .order_by(AuditLog.log_id.desc()).limit(20)
    ).all()
    return render_template("reports.html", history=[h.to_dict() for h in history])


@reports_bp.route("/api/reports/csv")
@admin_required
def csv_report():
    filename, content = report_service.build_csv_report()
    import io

    return send_file(
        io.BytesIO(content.encode("utf-8-sig")),  # BOM so Excel opens UTF-8 correctly
        mimetype="text/csv",
        as_attachment=True,
        download_name=filename,
    )


@reports_bp.route("/api/reports/pdf")
@admin_required
def pdf_report():
    filename, path = report_service.build_pdf_report()
    return send_file(
        path,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=filename,
    )


@reports_bp.route("/api/reports/summary")
@login_required
def summary():
    """Small JSON summary used by the reports page preview."""
    data = report_service._collect_report_data()
    return jsonify(
        ok=True,
        resources=len(data["resources"]),
        idle=data["idle"]["idle"],
        underutilized=data["idle"]["underutilized"],
        idle_waste=data["idle"]["estimated_monthly_waste"],
        cost=data["cost"]["mtd_cost"],
        potential_savings=data["cost"]["savings"]["potential_monthly"],
        open_recommendations=sum(1 for r in data["recommendations"] if r["status"] in ("NEW", "REVIEWED")),
        open_alerts=sum(1 for a in data["alerts"] if a["status"] == "OPEN"),
    )
