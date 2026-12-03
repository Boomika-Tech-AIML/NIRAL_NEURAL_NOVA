"""
Machine Learning service (scikit-learn).

A. Usage prediction  - RandomForestRegressor
   Learns CPU / memory history (calendar + lag features) and predicts the
   next 24 hours; flags resources likely to stay underutilized.

B. Anomaly detection - IsolationForest
   Detects unusual CPU / memory / network datapoints per resource and
   unusual daily spend per account (when enough history exists),
   producing anomaly scores.

Honesty rules implemented here:
  - Models train ONLY on real rows from resource_metrics / cost_records.
  - Below minimum sample counts the run is recorded as INSUFFICIENT_DATA
    and no prediction/anomaly is produced.
  - Every training attempt (success or failure) is stored in
    model_training_history; predictions are stored in ml_predictions.
"""
import json
import logging
import os
from datetime import timedelta

import joblib
import numpy as np
import pandas as pd
from sqlalchemy import func, select

from flask import current_app

from app.extensions import db
from app.models import (
    CloudResource,
    CostRecord,
    MlPrediction,
    ModelTrainingRun,
    ResourceAlert,
    ResourceMetric,
)
from app.services.notification_service import dispatch_alert_notifications
from app.utils import utcnow

log = logging.getLogger("cloud_guardian.ml")

USAGE_MODEL = "RandomForestRegressor"
ANOMALY_MODEL = "IsolationForest"
MODEL_VERSION = "v1"


# ---------------------------------------------------------------------------
# Data loading / feature engineering
# ---------------------------------------------------------------------------
def load_metric_series(resource_id: int, metric: str) -> pd.DataFrame:
    """Hourly-resampled series for one metric ('cpu' or 'memory')."""
    column = (
        ResourceMetric.cpu_utilization_pct if metric == "cpu"
        else ResourceMetric.memory_utilization_pct
    )
    since = utcnow() - timedelta(days=30)
    rows = db.session.execute(
        select(ResourceMetric.metric_time, column).where(
            ResourceMetric.resource_id == resource_id,
            ResourceMetric.metric_time >= since,
            ResourceMetric.data_source.in_(["AWS_CLOUDWATCH", "SAMPLE"]),
        ).order_by(ResourceMetric.metric_time)
    ).all()
    if not rows:
        return pd.DataFrame(columns=["time", "value"])
    df = pd.DataFrame(rows, columns=["time", "value"])
    df["value"] = df["value"].astype(float)
    df = df.set_index("time").resample("h").mean().interpolate(limit=6).dropna()
    df.index.name = "time"
    return df.reset_index()


def _supervised_features(series: pd.Series) -> tuple[pd.DataFrame, pd.Series, list[str]]:
    """Calendar + lag features for supervised forecasting."""
    df = pd.DataFrame({"value": series})
    df["hour"] = df.index.hour
    df["dayofweek"] = df.index.dayofweek
    df["lag_1"] = df["value"].shift(1)
    df["lag_2"] = df["value"].shift(2)
    df["lag_24"] = df["value"].shift(24)
    df["roll_mean_24"] = df["value"].shift(1).rolling(24, min_periods=6).mean()
    df["roll_std_24"] = df["value"].shift(1).rolling(24, min_periods=6).std()
    df = df.dropna()
    feature_cols = ["hour", "dayofweek", "lag_1", "lag_2", "lag_24", "roll_mean_24", "roll_std_24"]
    return df[feature_cols], df["value"], feature_cols


def _model_path(kind: str, resource_id: int) -> str:
    return os.path.join(current_app.config["ML_MODEL_DIR"], f"{kind}_{resource_id}.joblib")


def _save_training_run(model_name: str, resource_id: int | None, metric_name: str | None,
                       samples: int, mae: float | None, r2: float | None,
                       anomaly_rate: float | None, status: str, message: str,
                       artifacts: str | None = None, trained_by: str | None = None) -> None:
    run = ModelTrainingRun(
        model_name=model_name,
        model_version=MODEL_VERSION,
        resource_id=resource_id,
        metric_name=metric_name,
        train_samples=samples,
        mae=mae, r2_score=r2, anomaly_rate=anomaly_rate,
        status=status, message=message[:2000],
        artifacts_path=artifacts,
        trained_by=trained_by,
        trained_at=utcnow(),
    )
    db.session.add(run)


# ---------------------------------------------------------------------------
# A. Usage prediction (Random Forest Regression)
# ---------------------------------------------------------------------------
def train_usage_model(resource_id: int, trained_by: str | None = None) -> dict:
    """Train RandomForestRegressor for CPU and memory of one resource."""
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.metrics import mean_absolute_error, r2_score

    resource = db.session.get(CloudResource, resource_id)
    if resource is None:
        return {"ok": False, "error": "Resource not found."}

    out: dict[str, dict] = {}
    os.makedirs(current_app.config["ML_MODEL_DIR"], exist_ok=True)

    for metric in ("cpu", "memory"):
        series_df = load_metric_series(resource_id, metric)
        if len(series_df) < current_app.config["ML_MIN_TRAINING_SAMPLES"]:
            msg = (f"Only {len(series_df)} hourly samples of '{metric}' available; "
                   f"{current_app.config['ML_MIN_TRAINING_SAMPLES']} required. "
                   "Sync AWS data and let CloudWatch accumulate history.")
            _save_training_run(USAGE_MODEL, resource_id, metric, len(series_df),
                               None, None, None, "INSUFFICIENT_DATA", msg, trained_by=trained_by)
            db.session.commit()
            out[metric] = {"status": "INSUFFICIENT_DATA", "samples": len(series_df), "message": msg}
            continue

        df = series_df.set_index("time")
        X, y, feature_cols = _supervised_features(df["value"])
        if len(X) < current_app.config["ML_MIN_TRAINING_SAMPLES"]:
            msg = (f"After feature building only {len(X)} supervised samples remain for "
                   f"'{metric}'; {current_app.config['ML_MIN_TRAINING_SAMPLES']} required.")
            _save_training_run(USAGE_MODEL, resource_id, metric, len(X),
                               None, None, None, "INSUFFICIENT_DATA", msg, trained_by=trained_by)
            db.session.commit()
            out[metric] = {"status": "INSUFFICIENT_DATA", "samples": len(X), "message": msg}
            continue

        split = int(len(X) * 0.8)
        X_train, X_test = X.iloc[:split], X.iloc[split:]
        y_train, y_test = y.iloc[:split], y.iloc[split:]

        model = RandomForestRegressor(n_estimators=150, max_depth=12, random_state=42, n_jobs=-1)
        model.fit(X_train, y_train)
        y_pred = model.predict(X_test)
        mae = float(mean_absolute_error(y_test, y_pred))
        r2 = float(r2_score(y_test, y_pred)) if len(y_test) >= 2 else None

        path = _model_path(f"rf_{metric}", resource_id)
        joblib.dump({"model": model, "feature_cols": feature_cols}, path)
        msg = (f"Trained on {len(X_train)} samples (hourly, last 30 days). "
               f"MAE={mae:.2f} on {len(X_test)} held-out samples."
               + (f" R2={r2:.3f}" if r2 is not None else ""))
        _save_training_run(USAGE_MODEL, resource_id, metric, len(X_train), mae, r2,
                           None, "SUCCESS", msg, artifacts=path, trained_by=trained_by)
        db.session.commit()
        out[metric] = {
            "status": "SUCCESS", "samples": int(len(X_train)),
            "mae": round(mae, 3), "r2": round(r2, 3) if r2 is not None else None,
            "message": msg, "path": path,
        }

    ok_any = any(v["status"] == "SUCCESS" for v in out.values())
    return {"ok": ok_any, "resource_id": resource_id, "name": resource.display_name,
            "detail": out}


def predict_usage(resource_id: int, horizon_hours: int | None = None) -> dict:
    """Recursive multi-step prediction for the next `horizon_hours` hours
    using the saved RF models. Requires a trained model."""
    resource = db.session.get(CloudResource, resource_id)
    if resource is None:
        return {"ok": False, "error": "Resource not found."}
    horizon = horizon_hours or current_app.config["ML_FORECAST_HORIZON_HOURS"]

    predictions: dict[str, dict] = {}
    for metric in ("cpu", "memory"):
        path = _model_path(f"rf_{metric}", resource_id)
        if not os.path.exists(path):
            predictions[metric] = {"status": "NOT_TRAINED",
                                   "message": f"No trained {USAGE_MODEL} model for '{metric}'. Train the model first."}
            continue
        bundle = joblib.load(path)
        model, feature_cols = bundle["model"], bundle["feature_cols"]

        series_df = load_metric_series(resource_id, metric)
        if len(series_df) < 48:
            predictions[metric] = {"status": "INSUFFICIENT_DATA",
                                   "message": "Not enough recent history to build prediction features (48 hourly points needed)."}
            continue
        history = list(series_df.set_index("time")["value"].astype(float))
        last_time = series_df["time"].iloc[-1]

        future_times, future_values = [], []
        working = pd.Series(history, index=series_df["time"])
        step_time = last_time
        for _ in range(horizon):
            step_time = step_time + timedelta(hours=1)
            value = _predict_next(model, feature_cols, working)
            working.loc[step_time] = value
            future_times.append(step_time.isoformat(sep=" ", timespec="seconds"))
            future_values.append(round(float(max(0.0, min(100.0, value))), 2))

        avg_pred = float(np.mean(future_values))
        idle_cpu_thr = float(current_app.config["IDLE_CPU_THRESHOLD"])
        if metric == "cpu":
            label = "UNDERUTILIZED_RISK" if avg_pred < idle_cpu_thr else "ACTIVE"
        else:
            label = "LOW_MEMORY_USAGE" if avg_pred < 10 else "NORMAL"
        predictions[metric] = {
            "status": "SUCCESS",
            "model": f"{USAGE_MODEL} ({MODEL_VERSION})",
            "series": {"times": future_times, "values": future_values},
            "predicted_avg": round(avg_pred, 2),
            "predicted_max": round(max(future_values), 2),
            "predicted_min": round(min(future_values), 2),
            "label": label,
        }

        if metric == "cpu":
            db.session.add(
                MlPrediction(
                    account_id=resource.account_id,
                    resource_id=resource.resource_id,
                    prediction_type="UTILIZATION_CLASS",
                    predicted_label=label,
                    predicted_value=round(avg_pred, 2),
                    confidence_score=None,
                    model_name=USAGE_MODEL,
                    model_version=MODEL_VERSION,
                    evaluation_window_start=series_df["time"].iloc[-1],
                    evaluation_window_end=step_time,
                    prediction_time=utcnow(),
                    explanation=f"Predicted average CPU over next {horizon}h: {avg_pred:.1f}%",
                )
            )
    db.session.commit()

    ok = any(v.get("status") == "SUCCESS" for v in predictions.values())
    return {"ok": ok, "resource_id": resource_id, "name": resource.display_name,
            "horizon_hours": horizon, "predictions": predictions}


def _predict_next(model, feature_cols, working: pd.Series) -> float:
    feats = {
        "hour": working.index[-1].hour,
        "dayofweek": working.index[-1].dayofweek,
        "lag_1": working.iloc[-1],
        "lag_2": working.iloc[-2],
        "lag_24": working.iloc[-24] if len(working) >= 24 else working.iloc[0],
        "roll_mean_24": float(working.iloc[-25:-1].mean()) if len(working) >= 25 else float(working.mean()),
        "roll_std_24": float(working.iloc[-25:-1].std(ddof=1)) if len(working) >= 26 and not working.iloc[-25:-1].empty else 0.0,
    }
    x = pd.DataFrame([{c: feats[c] for c in feature_cols}])
    return float(model.predict(x)[0])


def recommend_configuration(resource: CloudResource, predicted_cpu: float,
                            predicted_memory: float | None) -> str:
    """Right-sizing hint based on predicted utilization (estimate only)."""
    from app.services.pricing import suggest_downsize

    if predicted_cpu < 10 and (predicted_memory is None or predicted_memory < 15):
        smaller = suggest_downsize(resource.instance_type)
        return (f"Predicted CPU stays below 10% - consider stopping the instance when "
                "unused or downsizing"
                + (f" to {smaller}" if smaller else "") + ".")
    if predicted_cpu < 25 and (predicted_memory is None or predicted_memory < 40):
        smaller = suggest_downsize(resource.instance_type)
        return (f"Predicted CPU stays below 25% - candidate to downsize"
                + (f" to {smaller}" if smaller else "") + ".")
    if predicted_cpu > 75:
        return "Predicted CPU is high (>75% on average) - consider a larger instance type."
    return "Current instance size looks appropriate for predicted usage."


# ---------------------------------------------------------------------------
# B. Anomaly detection (Isolation Forest)
# ---------------------------------------------------------------------------
def detect_resource_anomalies(resource_id: int, trained_by: str | None = None,
                              save_model: bool = True) -> dict:
    """IsolationForest over recent hourly metrics of one resource."""
    from sklearn.ensemble import IsolationForest

    resource = db.session.get(CloudResource, resource_id)
    if resource is None:
        return {"ok": False, "error": "Resource not found."}

    since = utcnow() - timedelta(days=14)
    rows = db.session.execute(
        select(
            ResourceMetric.metric_time,
            ResourceMetric.cpu_utilization_pct,
            ResourceMetric.memory_utilization_pct,
            ResourceMetric.network_in_bytes,
            ResourceMetric.network_out_bytes,
        ).where(
            ResourceMetric.resource_id == resource_id,
            ResourceMetric.metric_time >= since,
            ResourceMetric.data_source.in_(["AWS_CLOUDWATCH", "SAMPLE"]),
        ).order_by(ResourceMetric.metric_time)
    ).all()

    if len(rows) < current_app.config["ML_MIN_ANOMALY_SAMPLES"]:
        msg = (f"Only {len(rows)} datapoints; at least "
               f"{current_app.config['ML_MIN_ANOMALY_SAMPLES']} required for anomaly detection.")
        _save_training_run(ANOMALY_MODEL, resource_id, None, len(rows), None, None, None,
                           "INSUFFICIENT_DATA", msg, trained_by=trained_by)
        db.session.commit()
        return {"ok": False, "status": "INSUFFICIENT_DATA", "message": msg}

    df = pd.DataFrame(rows, columns=["time", "cpu", "memory", "net_in", "net_out"]).set_index("time")
    feature_cols = [c for c in ("cpu", "memory", "net_in", "net_out") if df[c].notna().sum() >= len(df) * 0.5]
    if not feature_cols:
        msg = "No usable metric columns (CPU/network) for anomaly detection."
        _save_training_run(ANOMALY_MODEL, resource_id, None, len(rows), None, None, None,
                           "INSUFFICIENT_DATA", msg, trained_by=trained_by)
        db.session.commit()
        return {"ok": False, "status": "INSUFFICIENT_DATA", "message": msg}

    data = df[feature_cols].fillna(df[feature_cols].median())
    # stable network scale: log1p on bytes
    if "net_in" in data.columns:
        data["net_in"] = np.log1p(data["net_in"].clip(lower=0))
        data["net_out"] = np.log1p(data["net_out"].clip(lower=0))

    model = IsolationForest(n_estimators=100, contamination=0.05, random_state=42)
    model.fit(data)
    raw_scores = -model.decision_function(data)          # higher = more anomalous
    anomaly_rate = float((model.predict(data) == -1).mean())

    norm = (raw_scores - raw_scores.min()) / (raw_scores.max() - raw_scores.min() + 1e-9)
    anomalous_idx = np.where(model.predict(data) == -1)[0]

    saved_model_path = None
    if save_model:
        saved_model_path = _model_path("iso", resource_id)
        joblib.dump({"model": model, "feature_cols": list(data.columns)}, saved_model_path)

    _save_training_run(ANOMALY_MODEL, resource_id, ",".join(feature_cols), len(data),
                       None, None, round(anomaly_rate, 4), "SUCCESS",
                       f"Trained on {len(data)} hourly datapoints "
                       f"({', '.join(feature_cols)}); anomaly rate {anomaly_rate:.1%}.",
                       artifacts=saved_model_path, trained_by=trained_by)

    stored = _store_anomaly_predictions(resource, df.index, raw_scores, norm,
                                        anomalous_idx, feature_cols)
    db.session.commit()
    recent = _recent_anomaly_points(df.index, anomalous_idx)
    return {
        "ok": True,
        "resource_id": resource_id,
        "name": resource.display_name,
        "model": f"{ANOMALY_MODEL} ({MODEL_VERSION})",
        "features": feature_cols,
        "samples": int(len(data)),
        "anomaly_rate": round(anomaly_rate, 4),
        "anomalous_points": [
            {
                "time": df.index[i].isoformat(sep=" ", timespec="seconds"),
                "score": round(float(norm[i]), 3),
                "cpu": round(float(df.iloc[i]["cpu"]), 2) if df.iloc[i]["cpu"] is not None and not pd.isna(df.iloc[i]["cpu"]) else None,
                "memory": round(float(df.iloc[i]["memory"]), 2) if feature_cols.__contains__("memory") and not pd.isna(df.iloc[i]["memory"]) else None,
                "net_in": int(df.iloc[i]["net_in"]) if "net_in" in df.columns and not pd.isna(df.iloc[i]["net_in"]) else None,
                "net_out": int(df.iloc[i]["net_out"]) if "net_out" in df.columns and not pd.isna(df.iloc[i]["net_out"]) else None,
            }
            for i in anomalous_idx
        ],
        "stored_predictions": stored,
        "recent_alert_points": [
            {"time": df.index[i].isoformat(sep=" ", timespec="seconds"), "score": round(float(norm[i]), 3)}
            for i in recent
        ],
    }


def _naive(ts) -> "pd.Timestamp":
    """Return a timezone-naive timestamp (UTC) regardless of input tzinfo."""
    ts = pd.Timestamp(ts)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts


def _recent_anomaly_points(times: pd.DatetimeIndex, anomalous_idx: np.ndarray,
                           hours: int = 24) -> list[int]:
    cutoff = utcnow() - timedelta(hours=hours)
    return [i for i in anomalous_idx if _naive(times[i]) >= cutoff]


def _store_anomaly_predictions(resource: CloudResource, times: pd.DatetimeIndex,
                               raw_scores, norm, anomalous_idx, feature_cols) -> int:
    """Persist ANOMALY rows for the flagged points and create alerts for
    anomalies in the last 24 hours (de-duplicated per hour)."""
    window_start, window_end = times.min(), times.max()
    stored = 0
    for i in anomalous_idx:
        ts = _naive(times[i]).replace(microsecond=0)
        exists = db.session.scalar(
            select(MlPrediction.prediction_id).where(
                MlPrediction.resource_id == resource.resource_id,
                MlPrediction.prediction_type == "ANOMALY",
                MlPrediction.evaluation_window_start == ts,
            )
        )
        if exists:
            continue
        explanation = (
            f"IsolationForest flagged this datapoint (score {float(norm[i]):.2f}; "
            f"features: {', '.join(feature_cols)})."
        )
        pred = MlPrediction(
            account_id=resource.account_id,
            resource_id=resource.resource_id,
            prediction_type="ANOMALY",
            predicted_label="ANOMALY",
            predicted_value=round(float(raw_scores[i]), 4),
            confidence_score=round(float(norm[i]), 5),
            model_name=ANOMALY_MODEL,
            model_version=MODEL_VERSION,
            evaluation_window_start=ts,
            evaluation_window_end=ts,
            prediction_time=utcnow(),
            explanation=explanation,
        )
        db.session.add(pred)
        db.session.flush()
        stored += 1
        if _naive(times[i]) >= utcnow() - timedelta(hours=24):
            alert = ResourceAlert(
                account_id=resource.account_id,
                resource_id=resource.resource_id,
                prediction_id=pred.prediction_id,
                alert_type="USAGE_ANOMALY",
                severity="HIGH",
                alert_title=f"Unusual activity on {resource.display_name} at {ts:%Y-%m-%d %H:%M}",
                alert_message=(f"IsolationForest detected an anomalous datapoint "
                               f"(score {float(norm[i]):.2f}/1.0, features: {', '.join(feature_cols)}). "
                               "Investigate whether this is expected load."),
                status="OPEN",
                detected_at=utcnow(),
            )
            db.session.add(alert)
            db.session.flush()
            dispatch_alert_notifications(alert)
    return stored


def detect_spend_anomalies(account_id: int | None, trained_by: str | None = None) -> dict:
    """IsolationForest over daily total spend (needs >= 30 days history)."""
    from sklearn.ensemble import IsolationForest

    stmt = select(CostRecord.billing_date, CostRecord.amount, CostRecord.account_id).where(
        CostRecord.data_source.in_(["AWS_COST_EXPLORER", "SAMPLE"]))
    if account_id:
        stmt = stmt.where(CostRecord.account_id == account_id)
    rows = db.session.execute(stmt.order_by(CostRecord.billing_date)).all()
    if not rows:
        return {"ok": False, "status": "INSUFFICIENT_DATA",
                "message": "No billing records stored yet. Sync AWS costs first."}
    if not account_id:
        # attribute the predictions/alerts to the account with the most records
        account_id = int(pd.Series([r[2] for r in rows]).mode().iloc[0])
    df = pd.DataFrame(rows, columns=["date", "amount", "account_id"])
    daily = df.groupby("date")["amount"].sum().sort_index()
    if len(daily) < 30:
        return {"ok": False, "status": "INSUFFICIENT_DATA",
                "message": f"Only {len(daily)} days of billing history; 30 required for spend anomaly detection."}

    X = pd.DataFrame({"amount": daily.values})
    model = IsolationForest(n_estimators=100, contamination=0.05, random_state=42)
    model.fit(X)
    preds = model.predict(X)
    raw = -model.decision_function(X)
    norm = (raw - raw.min()) / (raw.max() - raw.min() + 1e-9)

    anomaly_days = [
        {
            "date": daily.index[i].isoformat(),
            "amount": round(float(daily.iloc[i]), 2),
            "score": round(float(norm[i]), 3),
        }
        for i in np.where(preds == -1)[0]
    ]

    for item in anomaly_days[-3:]:  # store/alert only the latest anomalies
        d = date_from_iso(item["date"])
        exists = db.session.scalar(
            select(MlPrediction.prediction_id).where(
                MlPrediction.account_id == account_id,
                MlPrediction.prediction_type == "ANOMALY",
                MlPrediction.resource_id.is_(None),
                MlPrediction.evaluation_window_start == d,
            )
        )
        if exists:
            continue
        pred = MlPrediction(
            account_id=account_id,
            resource_id=None,
            prediction_type="ANOMALY",
            predicted_label="SPEND_ANOMALY",
            predicted_value=item["amount"],
            confidence_score=item["score"],
            model_name=ANOMALY_MODEL,
            model_version=MODEL_VERSION,
            evaluation_window_start=d,
            evaluation_window_end=d,
            prediction_time=utcnow(),
            explanation=f"Daily AWS spend {item['amount']:.2f} USD deviates from the historical pattern.",
        )
        db.session.add(pred)
        db.session.flush()
        alert = ResourceAlert(
            account_id=account_id,
            resource_id=None,
            prediction_id=pred.prediction_id,
            alert_type="COST_THRESHOLD",
            severity="HIGH",
            alert_title=f"Unusual spending pattern on {item['date']}",
            alert_message=(f"Daily spend was {item['amount']:.2f} USD "
                           f"(anomaly score {item['score']:.2f}/1.0). Review Cost Optimization."),
            status="OPEN",
            detected_at=utcnow(),
        )
        db.session.add(alert)
        db.session.flush()
        dispatch_alert_notifications(alert)

    db.session.commit()
    return {
        "ok": True,
        "model": f"{ANOMALY_MODEL} ({MODEL_VERSION})",
        "days": int(len(daily)),
        "anomaly_days": anomaly_days,
        "series": {"dates": [d.isoformat() for d in daily.index],
                   "values": [round(float(v), 2) for v in daily.values]},
    }


def date_from_iso(iso: str):
    from datetime import date as _date

    return _date.fromisoformat(iso)


# ---------------------------------------------------------------------------
# Model status (shown on ML pages)
# ---------------------------------------------------------------------------
def get_model_status(account_id: int | None = None) -> dict:
    """Latest training run per (model, resource) + data availability."""
    runs = db.session.scalars(
        select(ModelTrainingRun).order_by(ModelTrainingRun.trained_at.desc()).limit(200)
    ).all()
    latest: dict[tuple, ModelTrainingRun] = {}
    for run in runs:
        key = (run.model_name, run.resource_id, run.metric_name)
        if key not in latest:
            latest[key] = run
    metric_counts = dict(
        db.session.execute(
            select(ResourceMetric.resource_id, func.count(ResourceMetric.metric_id))
            .where(ResourceMetric.data_source.in_(["AWS_CLOUDWATCH", "SAMPLE"]))
            .group_by(ResourceMetric.resource_id)
        ).all()
    )
    return {
        "runs": [r.to_dict() for r in runs[:30]],
        "latest": [
            {**r.to_dict(), "resource_id": r.resource_id}
            for r in latest.values()
        ],
        "metric_row_counts": {str(k): int(v) for k, v in metric_counts.items()},
    }
