-- Smart Cloud Cost & Idle Resource Guardian
-- MySQL 8.0+ database setup
-- Run this file in MySQL Workbench or the MySQL command-line client.
-- IMPORTANT: Never store AWS secret access keys in this database.
-- Use IAM roles / temporary credentials / environment variables for AWS access.

CREATE DATABASE IF NOT EXISTS cloud_guardian
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_0900_ai_ci;

USE cloud_guardian;

-- 1. AWS accounts connected to the application.
CREATE TABLE IF NOT EXISTS aws_accounts (
    account_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    account_name VARCHAR(100) NOT NULL,
    aws_account_number CHAR(12) NOT NULL,
    default_region VARCHAR(30) NOT NULL,
    connection_status ENUM('PENDING','CONNECTED','ERROR','DISCONNECTED')
        NOT NULL DEFAULT 'PENDING',
    last_sync_at DATETIME NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_aws_account_number (aws_account_number)
) ENGINE=InnoDB;

-- 2. Cloud resources such as EC2 instances.
CREATE TABLE IF NOT EXISTS cloud_resources (
    resource_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    account_id BIGINT UNSIGNED NOT NULL,
    provider ENUM('AWS') NOT NULL DEFAULT 'AWS',
    cloud_resource_id VARCHAR(150) NOT NULL,
    resource_type VARCHAR(60) NOT NULL DEFAULT 'EC2',
    resource_name VARCHAR(150) NULL,
    region VARCHAR(30) NOT NULL,
    instance_type VARCHAR(60) NULL,
    operating_system VARCHAR(60) NULL,
    resource_state ENUM('PENDING','RUNNING','STOPPED','TERMINATED','UNKNOWN')
        NOT NULL DEFAULT 'UNKNOWN',
    vcpu_count SMALLINT UNSIGNED NULL,
    memory_gb DECIMAL(10,2) NULL,
    first_seen_at DATETIME NULL,
    last_seen_at DATETIME NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_resources_account
        FOREIGN KEY (account_id) REFERENCES aws_accounts(account_id)
        ON DELETE CASCADE,
    UNIQUE KEY uq_cloud_resource (account_id, region, cloud_resource_id),
    KEY idx_resource_state (resource_state),
    KEY idx_resource_type_region (resource_type, region)
) ENGINE=InnoDB;

-- 3. Time-series resource metrics.
-- Memory is nullable because EC2 memory metrics require the CloudWatch Agent.
CREATE TABLE IF NOT EXISTS resource_metrics (
    metric_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    resource_id BIGINT UNSIGNED NOT NULL,
    metric_time DATETIME NOT NULL,
    cpu_utilization_pct DECIMAL(6,2) NULL,
    memory_utilization_pct DECIMAL(6,2) NULL,
    network_in_bytes BIGINT UNSIGNED NULL,
    network_out_bytes BIGINT UNSIGNED NULL,
    disk_read_bytes BIGINT UNSIGNED NULL,
    disk_write_bytes BIGINT UNSIGNED NULL,
    data_source ENUM('AWS_CLOUDWATCH','SAMPLE','MANUAL') NOT NULL DEFAULT 'AWS_CLOUDWATCH',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_metrics_resource
        FOREIGN KEY (resource_id) REFERENCES cloud_resources(resource_id)
        ON DELETE CASCADE,
    UNIQUE KEY uq_resource_metric_time_source (resource_id, metric_time, data_source),
    KEY idx_metrics_time (metric_time),
    KEY idx_metrics_resource_time (resource_id, metric_time)
) ENGINE=InnoDB;

-- 4. Cost records. Resource-level cost may be NULL when AWS billing data
-- is only available at service/account level.
CREATE TABLE IF NOT EXISTS cost_records (
    cost_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    account_id BIGINT UNSIGNED NOT NULL,
    resource_id BIGINT UNSIGNED NULL,
    billing_date DATE NOT NULL,
    service_name VARCHAR(100) NOT NULL,
    usage_type VARCHAR(150) NULL,
    amount DECIMAL(14,4) NOT NULL,
    currency CHAR(3) NOT NULL DEFAULT 'USD',
    data_source ENUM('AWS_COST_EXPLORER','SAMPLE','MANUAL') NOT NULL DEFAULT 'AWS_COST_EXPLORER',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_cost_account
        FOREIGN KEY (account_id) REFERENCES aws_accounts(account_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_cost_resource
        FOREIGN KEY (resource_id) REFERENCES cloud_resources(resource_id)
        ON DELETE SET NULL,
    KEY idx_cost_date (billing_date),
    KEY idx_cost_account_date (account_id, billing_date),
    KEY idx_cost_resource_date (resource_id, billing_date)
) ENGINE=InnoDB;

-- 5. ML outputs: anomaly/idle classification and cost forecasts.
CREATE TABLE IF NOT EXISTS ml_predictions (
    prediction_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    account_id BIGINT UNSIGNED NOT NULL,
    resource_id BIGINT UNSIGNED NULL,
    prediction_type ENUM('IDLE_RISK','ANOMALY','COST_FORECAST','UTILIZATION_CLASS')
        NOT NULL,
    predicted_label VARCHAR(100) NULL,
    predicted_value DECIMAL(16,4) NULL,
    confidence_score DECIMAL(6,5) NULL,
    model_name VARCHAR(100) NOT NULL,
    model_version VARCHAR(50) NULL,
    evaluation_window_start DATETIME NULL,
    evaluation_window_end DATETIME NULL,
    prediction_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    explanation TEXT NULL,
    CONSTRAINT fk_prediction_account
        FOREIGN KEY (account_id) REFERENCES aws_accounts(account_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_prediction_resource
        FOREIGN KEY (resource_id) REFERENCES cloud_resources(resource_id)
        ON DELETE SET NULL,
    KEY idx_prediction_time (prediction_time),
    KEY idx_prediction_type (prediction_type)
) ENGINE=InnoDB;

-- 6. Human-reviewable optimization recommendations.
CREATE TABLE IF NOT EXISTS recommendations (
    recommendation_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    account_id BIGINT UNSIGNED NOT NULL,
    resource_id BIGINT UNSIGNED NULL,
    prediction_id BIGINT UNSIGNED NULL,
    recommendation_type ENUM('REVIEW_IDLE','RIGHTSIZE','REVIEW_STORAGE',
        'SCHEDULE_STOP','INVESTIGATE_COST','OTHER') NOT NULL,
    title VARCHAR(180) NOT NULL,
    description TEXT NOT NULL,
    estimated_monthly_saving DECIMAL(14,4) NULL,
    currency CHAR(3) NOT NULL DEFAULT 'USD',
    status ENUM('NEW','REVIEWED','APPROVED','REJECTED','IMPLEMENTED')
        NOT NULL DEFAULT 'NEW',
    requires_human_approval BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at DATETIME NULL,
    CONSTRAINT fk_recommendation_account
        FOREIGN KEY (account_id) REFERENCES aws_accounts(account_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_recommendation_resource
        FOREIGN KEY (resource_id) REFERENCES cloud_resources(resource_id)
        ON DELETE SET NULL,
    CONSTRAINT fk_recommendation_prediction
        FOREIGN KEY (prediction_id) REFERENCES ml_predictions(prediction_id)
        ON DELETE SET NULL,
    KEY idx_recommendation_status (status),
    KEY idx_recommendation_created (created_at)
) ENGINE=InnoDB;

-- 7. Alerts for idle resources, unusual usage, and cost thresholds.
CREATE TABLE IF NOT EXISTS resource_alerts (
    alert_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    account_id BIGINT UNSIGNED NOT NULL,
    resource_id BIGINT UNSIGNED NULL,
    prediction_id BIGINT UNSIGNED NULL,
    alert_type ENUM('IDLE_RESOURCE','USAGE_ANOMALY','COST_THRESHOLD','SYNC_ERROR','OTHER')
        NOT NULL,
    severity ENUM('INFO','LOW','MEDIUM','HIGH','CRITICAL') NOT NULL DEFAULT 'MEDIUM',
    alert_title VARCHAR(180) NOT NULL,
    alert_message TEXT NOT NULL,
    status ENUM('OPEN','ACKNOWLEDGED','RESOLVED','DISMISSED') NOT NULL DEFAULT 'OPEN',
    detected_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at DATETIME NULL,
    CONSTRAINT fk_alert_account
        FOREIGN KEY (account_id) REFERENCES aws_accounts(account_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_alert_resource
        FOREIGN KEY (resource_id) REFERENCES cloud_resources(resource_id)
        ON DELETE SET NULL,
    CONSTRAINT fk_alert_prediction
        FOREIGN KEY (prediction_id) REFERENCES ml_predictions(prediction_id)
        ON DELETE SET NULL,
    KEY idx_alert_status_severity (status, severity),
    KEY idx_alert_detected (detected_at)
) ENGINE=InnoDB;

-- Helpful view for the backend/dashboard: latest-known resource details.
CREATE OR REPLACE VIEW v_cloud_resources AS
SELECT
    r.resource_id,
    a.account_name,
    a.aws_account_number,
    r.cloud_resource_id,
    r.resource_type,
    r.resource_name,
    r.region,
    r.instance_type,
    r.resource_state,
    r.vcpu_count,
    r.memory_gb,
    r.last_seen_at
FROM cloud_resources r
JOIN aws_accounts a ON a.account_id = r.account_id;

-- Helpful view: daily total costs by account and service.
CREATE OR REPLACE VIEW v_daily_service_costs AS
SELECT
    account_id,
    billing_date,
    service_name,
    currency,
    SUM(amount) AS total_amount
FROM cost_records
GROUP BY account_id, billing_date, service_name, currency;

-- No sample rows are inserted. Real AWS data will be inserted by the backend.
-- If you later add test records, mark their data_source as 'SAMPLE'.
