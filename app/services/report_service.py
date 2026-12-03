"""
Report generation service: CSV + PDF summaries covering resources,
idle detection, costs, savings, recommendations and alerts.
"""
import csv
import io
import os
from datetime import datetime

from flask import current_app
from reportlab.lib import colors
from reportlab.lib.units import cm
from reportlab.platypus import Table, TableStyle  # module level: used in helper type hints

from app.extensions import db
from app.models import (
    CloudResource,
    Recommendation,
    ResourceAlert,
)
from app.services import audit_service, cost_service
from app.services.idle_service import run_idle_detection
from app.utils import safe_filename, utcnow


def _collect_report_data(account_id: int | None = None) -> dict:
    idle_report = run_idle_detection(account_id)
    cost = cost_service.cost_overview(account_id)
    from sqlalchemy import select

    recs = db.session.scalars(
        select(Recommendation).order_by(Recommendation.recommendation_id.desc()).limit(20)
    ).all()
    alerts = db.session.scalars(
        select(ResourceAlert).order_by(ResourceAlert.alert_id.desc()).limit(20)
    ).all()
    resources = db.session.scalars(
        select(CloudResource).order_by(CloudResource.resource_id)
    ).all()
    return {
        "idle": idle_report,
        "cost": cost,
        "recommendations": [r.to_dict() for r in recs],
        "alerts": [a.to_dict() for a in alerts],
        "resources": [r.to_dict() for r in resources],
        "generated_at": utcnow(),
    }


def build_csv_report(account_id: int | None = None) -> tuple[str, str]:
    """Return (filename, csv_content) for a full inventory + cost report."""
    data = _collect_report_data(account_id)
    out = io.StringIO()
    writer = csv.writer(out)

    writer.writerow(["Smart Cloud Cost & Idle Resource Guardian - Report"])
    writer.writerow(["Generated (UTC)", data["generated_at"].isoformat(sep=" ", timespec="seconds")])
    writer.writerow([])

    writer.writerow(["RESOURCES"])
    writer.writerow(["Resource ID", "Name", "Region", "Type", "State", "Instance type", "OS",
                     "Avg CPU %", "Avg Mem %", "Classification", "Est. monthly cost USD",
                     "Est. monthly saving USD"])
    for item in data["idle"]["results"]:
        writer.writerow([
            item["cloud_resource_id"], item["name"] or "", item["region"], "EC2",
            item["state"], item["instance_type"] or "", "",  # OS not carried in idle result
            item["avg_cpu"] if item["avg_cpu"] is not None else "-",
            item["avg_memory"] if item["avg_memory"] is not None else "-",
            item["classification"],
            item["monthly_cost_estimate"],
            item["estimated_monthly_saving"],
        ])
    writer.writerow([])

    writer.writerow(["COST SUMMARY (actual billing data = AWS Cost Explorer)"])
    c = data["cost"]
    writer.writerow(["Month-to-date cost", f"{c['mtd_cost']:.2f} {c['currency']}"])
    writer.writerow(["Last 30 days cost", f"{c['last_30d_cost']:.2f} {c['currency']}"])
    writer.writerow(["Idle waste (ESTIMATE, hourly x 720)", f"{c['idle']['idle_monthly_waste']:.2f} USD"])
    writer.writerow(["Potential savings from open recommendations (ESTIMATE)",
                     f"{c['savings']['potential_monthly']:.2f} USD"])
    writer.writerow([])

    writer.writerow(["SERVICE BREAKDOWN (last 90 days, actual)"])
    writer.writerow(["Service", "Amount"])
    for label, value in zip(c["services"]["labels"], c["services"]["values"]):
        writer.writerow([label, value])
    writer.writerow([])

    writer.writerow(["LATEST RECOMMENDATIONS"])
    writer.writerow(["ID", "Type", "Title", "Status", "Est. monthly saving USD"])
    for rec in data["recommendations"]:
        writer.writerow([rec["recommendation_id"], rec["recommendation_type"], rec["title"],
                         rec["status"], rec["estimated_monthly_saving"] if rec["estimated_monthly_saving"] is not None else "-"])
    writer.writerow([])

    writer.writerow(["LATEST ALERTS"])
    writer.writerow(["ID", "Type", "Severity", "Title", "Status", "Detected"])
    for alert in data["alerts"]:
        writer.writerow([alert["alert_id"], alert["alert_type"], alert["severity"],
                         alert["alert_title"], alert["status"], alert["detected_at"]])

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"cloud_guardian_report_{stamp}.csv"
    audit_service.record_for_current_user("REPORT_GENERATED", resource_type="REPORT", resource_ref=filename)
    return filename, out.getvalue()


def build_pdf_report(account_id: int | None = None) -> tuple[str, str]:
    """Return (filename, absolute_path) of a generated PDF report."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    data = _collect_report_data(account_id)
    c = data["cost"]
    out_dir = current_app.config["REPORT_OUTPUT_DIR"]
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"cloud_guardian_report_{stamp}.pdf"
    path = os.path.join(out_dir, filename)

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=18, spaceAfter=6)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=13, spaceBefore=10, spaceAfter=4)
    body = ParagraphStyle("body", parent=styles["BodyText"], fontSize=9, leading=12)

    doc = SimpleDocTemplate(path, pagesize=A4, topMargin=1.5 * cm, bottomMargin=1.5 * cm)
    story = [
        Paragraph("Smart Cloud Cost &amp; Idle Resource Guardian", h1),
        Paragraph(f"Report generated (UTC): {data['generated_at']:%Y-%m-%d %H:%M:%S}", body),
        Paragraph("Actual costs come from AWS Cost Explorer; idle waste and savings are "
                  "<b>estimates</b> (hourly cost x 720) and clearly labelled as such.", body),
        Spacer(1, 6),

        Paragraph("1. Executive summary", h2),
        summary_table(c, styles),
        Spacer(1, 6),

        Paragraph("2. Resource utilization &amp; idle detection", h2),
        resource_table(data, styles),
        Spacer(1, 6),

        Paragraph("3. Cost trends (actual AWS Cost Explorer data)", h2),
        cost_tables(c, styles),
        Spacer(1, 6),

        Paragraph("4. Latest recommendations", h2),
        recommendation_table(data, styles),
        Spacer(1, 6),

        Paragraph("5. Latest alerts", h2),
        alert_table(data, styles),
    ]
    doc.build(story)
    audit_service.record_for_current_user("REPORT_GENERATED", resource_type="REPORT", resource_ref=filename)
    return filename, path


def summary_table(c: dict, styles) -> Table:
    rows = [
        ["Metric", "Value", "Source"],
        ["Month-to-date cost", f"{c['mtd_cost']:.2f} {c['currency']}", "AWS Cost Explorer (actual)"],
        ["Last 30 days cost", f"{c['last_30d_cost']:.2f} {c['currency']}", "AWS Cost Explorer (actual)"],
        ["Monthly budget", f"{c['budget']['budget_monthly']:.2f} USD" if c["budget"]["configured"] else "Not configured", "Configuration"],
        ["Idle resources", str(c["idle"]["idle_count"]), "Idle detection"],
        ["Idle monthly waste", f"{c['idle']['idle_monthly_waste']:.2f} USD", "ESTIMATE (hourly x 720)"],
        ["Underutilized resources", str(c["idle"]["underutilized_count"]), "Idle detection"],
        ["Potential monthly savings", f"{c['savings']['potential_monthly']:.2f} USD", "ESTIMATE from open recommendations"],
    ]
    t = Table(rows, colWidths=[6 * cm, 5 * cm, 6 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d1d5db")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return t


def resource_table(data: dict, styles) -> Table:
    rows = [["Resource", "Region", "Type", "State", "Avg CPU %", "Avg Mem %", "Class", "Est. cost/mo (USD)"]]
    for item in data["idle"]["results"]:
        rows.append([
            item["name"] or item["cloud_resource_id"],
            item["region"], item["instance_type"] or "-", item["state"],
            f"{item['avg_cpu']:.1f}" if item["avg_cpu"] is not None else "-",
            f"{item['avg_memory']:.1f}" if item["avg_memory"] is not None else "-",
            item["classification"], f"{item['monthly_cost_estimate']:.2f}",
        ])
    t = Table(rows, colWidths=[4.2 * cm, 1.9 * cm, 2.4 * cm, 1.8 * cm, 1.7 * cm, 1.8 * cm, 2.4 * cm, 2.6 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d1d5db")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
    ]))
    return t


def cost_tables(c: dict, styles) -> Table:
    rows = [["Month", "Total"]]
    for label, value in zip(c["monthly"]["labels"], c["monthly"]["values"]):
        rows.append([label, f"{value:.2f} {c['currency']}"])
    if len(rows) == 1:
        rows.append(["No billing data synced yet", "-"])
    t = Table(rows, colWidths=[6 * cm, 6 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d1d5db")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
    ]))
    return t


def recommendation_table(data: dict, styles) -> Table:
    rows = [["ID", "Type", "Title", "Status", "Est. saving/mo (USD)"]]
    for rec in data["recommendations"][:10]:
        rows.append([
            str(rec["recommendation_id"]), rec["recommendation_type"],
            rec["title"][:60],
            rec["status"],
            f"{rec['estimated_monthly_saving']:.2f}" if rec["estimated_monthly_saving"] is not None else "-",
        ])
    if len(rows) == 1:
        rows.append(["-", "No recommendations yet", "-", "-", "-"])
    t = Table(rows, colWidths=[1.2 * cm, 3 * cm, 7.6 * cm, 2.4 * cm, 3.6 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d1d5db")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
    ]))
    return t


def alert_table(data: dict, styles) -> Table:
    rows = [["ID", "Type", "Severity", "Title", "Status", "Detected"]]
    for alert in data["alerts"][:10]:
        rows.append([
            str(alert["alert_id"]), alert["alert_type"], alert["severity"],
            alert["alert_title"][:55], alert["status"], str(alert["detected_at"]),
        ])
    if len(rows) == 1:
        rows.append(["-", "No alerts yet", "-", "-", "-", "-"])
    t = Table(rows, colWidths=[1.2 * cm, 2.8 * cm, 1.8 * cm, 6.4 * cm, 2.4 * cm, 3.2 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d1d5db")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
    ]))
    return t
