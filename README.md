# Smart Cloud Cost & Idle Resource Guardian

A complete, working Flask + MySQL 8.0 + AWS (Boto3) + Machine Learning application that
connects to your real AWS account, monitors EC2 utilization, detects idle/underutilized
resources, predicts future usage (Random Forest), detects anomalies (Isolation Forest),
analyses costs (AWS Cost Explorer) and helps administrators **decide before acting** -
every real AWS action requires explicit admin approval and confirmation.

> Honesty by design: actual costs always come from AWS Cost Explorer and are labelled
> **actual**; idle waste / savings / right-sizing figures use the documented estimate
> `Monthly Cost = Hourly Cost x 720` and are labelled **estimate**. The app never
> pretends untrained models are trained, never marks notifications "sent" that were not,
> and never stores or displays fake data as live AWS data (sample rows carry
> `data_source = SAMPLE`).

---

## 1. Features

| Area | What works |
|---|---|
| Auth | Login / first-run registration (first user = ADMIN), roles ADMIN & VIEWER, CSRF protection, hashed passwords (Werkzeug), audit log of every action |
| AWS integration | Connect via STS (`GetCallerIdentity`), sync EC2 inventory across multiple regions, CloudWatch metrics (CPU/network/disk hourly; memory when CloudWatch Agent is installed), Cost Explorer daily-by-service (30 days) + best-effort per-resource, connection status & sync error alerts |
| Idle detection | Configurable CPU/memory thresholds (defaults 5% / 10%) + lookback window, BOTH conditions required, `INSUFFICIENT_DATA` when metrics are missing (never mislabelled idle), underutilization classification, estimated monthly waste, automatic REVIEW_IDLE recommendations + IDLE_RESOURCE alerts |
| Machine learning | Random Forest usage prediction (next 24h CPU & memory, MAE/R² on hold-out), right-sizing hints, Isolation Forest anomaly detection (CPU/memory/network, anomaly scores 0-1), spend anomaly detection on 30+ days billing, all training runs stored in `model_training_history`, predictions in `ml_predictions`, persisted models in `ml_models/saved_models/` |
| Cost optimization | Daily / weekly / monthly cost charts, service & resource breakdowns, month-to-date actuals, idle waste (estimate), potential savings from recommendations (estimate), budget monitoring with 80%/100% alerts, right-sizing suggestions, Random Forest cost forecast |
| Recommendations | Auto-generated, status workflow NEW -> APPROVED / REJECTED -> IMPLEMENTED, admin-only approval, real EC2 stop/restart behind a typed-confirmation dialog, fully audit-logged |
| Alerts & notifications | Alert list with severity filters + acknowledge/resolve/dismiss, SMTP email (encrypted password at rest, test-send button), Firebase Cloud Messaging push (HTTP v1, service-account JSON, device registration, real delivery status per device), budget + thresholds UI |
| Reports | CSV + PDF summaries (resources, classifications, costs, savings, recommendations, alerts), generation audit-logged |
| Admin panel | User management (create / role / enable / reset password / delete), system health, stats |
| History | Full audit log with search, action filter, pagination |
The most important part of our project is:
1. Detect idle servers.
2. Identify underutilised servers.
3. Detect unused storage.
4. Identify unattached storage volumes.
5. Detect unused IP addresses.
6. Identify resources running without meaningful workloads.
7. Detect resources that have been inactive for a long time.
8. Show how much money is being wasted on idle resources.
All 15 UI pages: Login, Registration, Dashboard, AWS Connection, EC2 Instance Monitoring,
Server Details, Idle Detection, Usage Prediction, Anomaly Detection, Cost Optimization,
Cost Forecast, Recommendations, Alerts & Notifications, Reports, Admin Panel,
Activity History.

---

## 2. Technology stack

Python 3.10+ (tested on 3.12) - Flask 3 - MySQL 8.0 (existing `cloud_guardian` schema,
SQLAlchemy + PyMySQL) - Boto3 (EC2 / CloudWatch / Cost Explorer / STS) - Pandas / NumPy -
scikit-learn (RandomForestRegressor,IsolationForest) + joblib - Chart.js 4 - Bootstrap 5
(dark SaaS theme) - SMTP email - Firebase Cloud Messaging HTTP v1 - ReportLab (PDF,CSV).

---

## 3. Project structure

```
cloud_guardian/
├── run.py                     # start the app:  python run.py
├── config.py                  # reads .env (no hardcoded secrets)
├── requirements.txt
├── .env.example               # copy to .env and fill in
├── pytest.ini
├── app/
│   ├── __init__.py            # app factory, blueprints, filters, error handlers
│   ├── extensions.py          # SQLAlchemy instance
│   ├── security.py            # login/session, RBAC decorators, CSRF
│   ├── crypto.py              # Fernet encryption for SMTP password
│   ├── utils.py
│   ├── models/                # core.py (4 existing tables), ml.py, workflow.py,
│   │                          # auth.py (users/audit), notifications.py (settings/devices)
│   ├── routes/                # 14 blueprints (auth, dashboard, aws, resources, idle,
│   │                          # ml, anomaly, cost, forecast, recommendations,
│   │                          # alerts, reports, admin, history)
│   ├── services/              # aws_service, idle_service, ml_service, cost_service,
│   │                          # notification_service, ec2_actions, report_service,
│   │                          # audit_service, settings_service, pricing (estimates)
│   ├── templates/             # base + 15 pages + errors
│   └── static/                # css/style.css, js/main.js
├── database/
│   ├── migrate.py             # idempotent migration runner (also `flask init-app`)
│   ├── migrations/            # 001_add_application_tables.sql
│   └── seed_data.py           # SAMPLE demo data (clearly labelled, --remove supported)
├── ml_models/
│   ├── train_model.py         # CLI training (--list / --resource / --all / --status)
│   └── saved_models/          # joblib model artifacts
└── tests/                     # pytest suite (70 tests)
```

---

## 4. Installation on Windows (exact commands)

> **One-click option:** extract the archive, then simply double-click
> **`setup_and_run.bat`** - it creates the virtualenv, installs dependencies,
> opens `.env` for your DB password, applies migrations and starts the app.
> Use **`run_tests.bat`** to run the 70-test suite. The manual steps below do
> the same thing explicitly.

### 4.1 Prerequisites
- **Python 3.10+** - https://www.python.org/downloads/ (tick *Add python.exe to PATH*)
- **MySQL 8.0** - already installed and running on your laptop, database
  `cloud_guardian` already created from `cloud_guardian_mysql_setup.sql`, user
  `guardian_app` already exists with its password in your local `.env`.

### 4.2 Get the project + virtual environment

```bat
cd C:\path\where\you\extracted\cloud_guardian

python -m venv venv
venv\Scripts\activate

python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 4.3 Create the `.env` file

Copy the template and fill in YOUR values (the DB password is the one already in your
local `.env` / MySQL setup - never commit this file):

```bat
copy .env.example .env
notepad .env
```

Minimum required values:

```ini
SECRET_KEY=<run: python -c "import secrets; print(secrets.token_hex(32))">
DB_HOST=localhost
DB_PORT=3306
DB_NAME=cloud_guardian
DB_USER=guardian_app
DB_PASSWORD=<your guardian_app password>
```

### 4.4 Apply the additional-table migration (idempotent, never touches existing tables)

```bat
flask init-app
```

Expected output: `Applied 1 migration file(s).` - creates `users`, `audit_logs`,
`notification_settings`, `notification_devices`, `app_settings`,
`model_training_history` (all `CREATE TABLE IF NOT EXISTS`).

### 4.5 (Optional) Insert SAMPLE demo data

Your AWS account has no EC2 instances yet - to explore every feature offline:

```bat
python database\seed_data.py          # insert (rows are labelled SAMPLE)
python database\seed_data.py --remove # remove again later
```

### 4.6 Run the application

```bat
python run.py
```

Open **http://127.0.0.1:5000** - the first visit redirects to registration; that first
account becomes the **ADMIN**. Then:
1. AWS Connection -> **Test connection** / **Connect AWS** / **Refresh / Sync AWS data**
2. EC2 Monitoring -> search / filter / open instance details
3. Idle Detection -> **Run detection**
4. Usage Prediction -> **Train** then **Predict**
5. Anomaly Detection -> **Detect anomalies** / **Scan daily spend**
6. Cost Optimization / Cost Forecast -> charts, budget, forecast
7. Recommendations -> **Approve** -> **Stop EC2** (typed confirmation)
8. Alerts & Notifications -> email / FCM / budget
9. Reports -> download CSV / PDF

### 4.7 Run the tests

```bat
set TEST_DB=mysql
pytest
```

70 tests run against your real MySQL `cloud_guardian` database (fixtures clean up after
themselves). Without MySQL they automatically fall back to SQLite (a warning is printed).

---

## 5. AWS credentials & IAM configuration

The app uses the **standard AWS credential chain** - in order of convenience:

**Option A - named profile (recommended on a laptop):**

```bat
aws configure --profile cloud-guardian
```

Then in `.env`:
```ini
AWS_PROFILE=cloud-guardian
AWS_DEFAULT_REGION=us-east-1
AWS_SYNC_REGIONS=us-east-1,us-west-2      (optional, comma-separated)
```

**Option B - environment variables in `.env`:**
```ini
AWS_ACCESS_KEY_ID=AKIA...
AWS_SECRET_ACCESS_KEY=...
```
(Keep `.env` out of git - it already is in `.gitignore`. Prefer Option A.)

**Option C - IAM role** (if you later host the app on EC2): no keys needed at all.

### Least-privilege IAM policy

Attach this policy to the IAM user/role (adjust regions):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "ReadIdentity", "Effect": "Allow",
     "Action": ["sts:GetCallerIdentity"], "Resource": "*"},
    {"Sid": "ReadEc2", "Effect": "Allow",
     "Action": ["ec2:DescribeInstances", "ec2:DescribeRegions", "ec2:StopInstances",
                "ec2:StartInstances"], "Resource": "*"},
    {"Sid": "ReadMetrics", "Effect": "Allow",
     "Action": ["cloudwatch:GetMetricData", "cloudwatch:ListMetrics"], "Resource": "*"},
    {"Sid": "ReadCost", "Effect": "Allow",
     "Action": ["ce:GetCostAndUsage", "ce:GetCostAndUsageWithResources"], "Resource": "*"}
  ]
}
```

Notes:
- `ec2:StopInstances` / `ec2:StartInstances` are only needed if you want the stop /
  restart actions; you can remove them for a strictly read-only deployment.
- For **resource-level cost data**: AWS Billing -> Cost Management -> Cost Explorer ->
  enable, and activate "Resource-level data" (takes ~24h to populate).
- For **memory metrics**: install the CloudWatch Agent on your instances
  (`mem_used_percent`). Without it, memory shows "n/a" and idle detection correctly
  reports `INSUFFICIENT_DATA` instead of guessing.

---

## 6. Email (SMTP) and mobile (FCM) notifications

### Email
Alerts & Notifications -> **Email (SMTP)** tab. Example (Gmail with app password):
host `smtp.gmail.com`, port 587, STARTTLS on, username = your address, password =
[App Password](https://myaccount.google.com/apppasswords). Save, then **Send test email**.
The password is stored **encrypted** (Fernet, key derived from `SECRET_KEY`). Email is
sent automatically for HIGH/CRITICAL alerts (sync errors, usage anomalies, budget).

### Mobile push (FCM)
1. Create a Firebase project -> Project settings -> Service accounts ->
   **Generate new private key** (JSON file).
2. Alerts & Notifications -> **Mobile (FCM)** tab: enable, set project id and the JSON
   path (e.g. `C:\firebase\service-account.json`), save.
3. Register your device's FCM token (from your Android/iOS/web client).
4. **Send test push** - the real FCM HTTP-v1 result is stored per device and displayed.

Nothing is claimed to be operational until the credentials actually work - both test
buttons report the true provider response.

---

## 7. Machine-learning notes

- Training needs `ML_MIN_TRAINING_SAMPLES` (default 50) hourly metric rows per resource;
  anomaly detection needs 30; cost forecasting needs 14 days of billing history. Below
  that, the run is recorded as `INSUFFICIENT_DATA` - the UI shows data availability so
  you always know why.
- Models: `RandomForestRegressor` (n_estimators=150) with calendar + lag + rolling
  features, chronologically split 80/20 with MAE and R² reported; `IsolationForest`
  (contamination 0.05) with normalized anomaly scores.
- Train from the UI or the CLI:

```bat
python ml_models\train_model.py --list          # resources + row counts
python ml_models\train_model.py --resource 3    # train one resource
python ml_models\train_model.py --all           # train all RUNNING resources
python ml_models\train_model.py --status        # recent training runs
```

---

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Access denied for user 'guardian_app'` | Wrong `DB_PASSWORD` in `.env`; verify with: `mysql -u guardian_app -p cloud_guardian -e "SELECT 1"` |
| `Can't connect to MySQL on localhost:3306` | MySQL service not running (Windows services -> MySQL80 -> Start) |
| `Applied 0 migration file(s)` | Already applied (tracked in `app_settings`) - normal |
| AWS test fails: *No AWS credentials found* | Configure `AWS_PROFILE` or keys in `.env` (section 5); or `aws configure` |
| AWS test fails: *InvalidClientTokenId* | Wrong access key / secret; re-create the key |
| AWS test fails: *AccessDenied* | IAM policy missing (section 5); note `ce:` APIs work only in `us-east-1`/`us-east-2` regions for the caller |
| Sync shows "region X" errors | Region disabled for the account or transient throttling - retry; check `AWS_SYNC_REGIONS` |
| Memory column shows n/a | CloudWatch Agent not installed on the instance |
| Cost page empty | Run sync; Cost Explorer data may take minutes; resource-level costs need activation (section 5) |
| ML page says INSUFFICIENT_DATA | Not enough history yet - keep syncing daily or insert SAMPLE data (`database\seed_data.py`) |
| CSRF token error on a POST | Session expired - refresh the page and log in again |
| Port 5000 already in use | `set PORT=5001` then `python run.py` |
| `pytest` cannot reach MySQL | It falls back to SQLite automatically; force MySQL with `set TEST_DB=mysql` |

---

## 9. Security summary

- Passwords hashed (Werkzeug scrypt/pbkdf2); session cookie HttpOnly + SameSite=Lax,
  permanent 8 h; CSRF token on every form and AJAX POST.
- RBAC: ADMIN vs VIEWER enforced server-side on every mutating endpoint; the last admin
  cannot be deleted or demoted.
- AWS secret keys never stored in the DB or sent to the frontend; SMTP password stored
  Fernet-encrypted; `.env` git-ignored.
- All SQL via SQLAlchemy bound parameters (no string interpolation); request body size
  capped at 8 MB.
- Every EC2 stop/restart requires: ADMIN role + APPROVED recommendation + typed resource
  id confirmation + successful AWS call, and is written to `audit_logs` with user,
  action, resource, IP and timestamp. Nothing runs automatically.
- MySQL stays local (localhost); do not expose port 3306 publicly.

---

## 10. Test coverage (tests/)

`tests/test_db.py` (connectivity, schema integrity, views) - `test_routes.py` (auth,
RBAC, pages, APIs) - `test_idle.py` (idle rule, both-conditions, insufficient-data,
persistence, idempotency) - `test_ml.py` (RF training/prediction, insufficient-data
refusal, not-trained honesty, IsolationForest spike detection, spend anomalies, model
status) - `test_cost.py` (aggregations, estimate labels, savings, forecast incl.
short-history refusal, budget) - `test_recommendations.py` (approve/reject, EC2 action
safety: approval required, confirmation matching, graceful credential failures, audit)
- `test_reports_notifications.py` (CSV/PDF, honest notification failures, encrypted
SMTP password, device registration) - `test_aws.py` (missing-credential behaviour,
pricing estimator, sync error alerts) - `test_security.py` (hashing, RBAC, config).

All 70 tests pass against a real MySQL 8.0 database (see delivery notes).
