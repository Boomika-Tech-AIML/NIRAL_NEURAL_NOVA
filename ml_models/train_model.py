"""
Standalone ML training CLI (can be run outside the web app).

Usage (from the project root, virtualenv active):
    python ml_models/train_model.py --list                 # show resources & data availability
    python ml_models/train_model.py --resource <db_id>     # train usage models for one resource
    python ml_models/train_model.py --all                  # train for all RUNNING resources
    python ml_models/train_model.py --status               # show last training runs

The script uses the same services as the web app (app.services.ml_service),
so models trained here are immediately usable on the ML page and vice versa.
"""
import os
import sys

# make "app" and "config" importable when invoked from project root or from ml_models/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import CloudResource, ResourceMetric  # noqa: E402


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Train Cloud Guardian ML models from the CLI")
    parser.add_argument("--list", action="store_true", help="list resources and metric row counts")
    parser.add_argument("--resource", type=int, help="train usage models for one resource id")
    parser.add_argument("--all", action="store_true", help="train for all RUNNING resources")
    parser.add_argument("--status", action="store_true", help="show recent training runs")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        if args.list:
            from sqlalchemy import func, select

            rows = db.session.execute(
                select(
                    CloudResource.resource_id,
                    CloudResource.resource_name,
                    CloudResource.cloud_resource_id,
                    CloudResource.resource_state,
                    func.count(ResourceMetric.metric_id),
                ).outerjoin(ResourceMetric, ResourceMetric.resource_id == CloudResource.resource_id)
                .group_by(CloudResource.resource_id, CloudResource.resource_name,
                          CloudResource.cloud_resource_id, CloudResource.resource_state)
                .order_by(CloudResource.resource_id)
            ).all()
            print(f"{'ID':>5}  {'STATE':<10} {'ROWS':>6}  NAME / ID")
            for rid, name, cid, state, count in rows:
                print(f"{rid:>5}  {state:<10} {count:>6}  {name or '-'} / {cid}")
            return 0

        if args.status:
            from app.services import ml_service

            status = ml_service.get_model_status()
            runs = status["runs"]
            if not runs:
                print("No training runs recorded yet.")
            for run in runs:
                print(f"#{run['run_id']} [{run['status']}] {run['model_name']} "
                      f"resource={run['resource_id']} metric={run['metric_name']} "
                      f"samples={run['train_samples']} at {run['trained_at']}")
            return 0

        if args.resource:
            result = ml_service_train(args.resource)
            print_result(result)
            return 0 if result.get("ok") else 1

        if args.all:
            from sqlalchemy import select

            resources = db.session.scalars(
                select(CloudResource).where(CloudResource.resource_state == "RUNNING").limit(10)
            ).all()
            if not resources:
                print("No RUNNING resources found in the database. Sync AWS data or run database/seed_data.py --demo first.")
                return 1
            failures = 0
            for res in resources:
                result = ml_service_train(res.resource_id)
                print_result(result)
                if not result.get("ok"):
                    failures += 1
            return 0 if failures == 0 else 1

        parser.print_help()
        return 0


def ml_service_train(resource_id: int) -> dict:
    from app.services import ml_service

    return ml_service.train_usage_model(resource_id, trained_by="cli")


def print_result(result: dict) -> None:
    if not result.get("ok"):
        print(f"[WARN] resource {result.get('resource_id')}: models not trained "
              f"(insufficient data or missing resource).")
        return
    for metric, detail in (result.get("detail") or {}).items():
        if detail.get("status") == "SUCCESS":
            r2 = f", R2={detail['r2']:.3f}" if detail.get("r2") is not None else ""
            print(f"[OK]   resource {result['resource_id']} '{metric}': "
                  f"MAE={detail['mae']}{r2} ({detail['samples']} samples)")
        else:
            print(f"[SKIP] resource {result['resource_id']} '{metric}': {detail.get('message')}")


if __name__ == "__main__":
    raise SystemExit(main())
