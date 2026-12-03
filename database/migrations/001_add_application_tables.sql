-- Migration 001: additional application tables
-- Adds users/audit/notification/settings/model-history tables.
-- Idempotent: CREATE TABLE IF NOT EXISTS - never alters or drops existing
-- tables from cloud_guardian_mysql_setup.sql.

USE cloud_guardian;

-- 1. Application users (admin login, role-based access control)
CREATE TABLE IF NOT EXISTS users (
    user_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(64) NOT NULL,
    email VARCHAR(120) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role ENUM('ADMIN','VIEWER') NOT NULL DEFAULT 'VIEWER',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at DATETIME NULL DEFAULT NULL,
    last_login_at DATETIME NULL DEFAULT NULL,
    UNIQUE KEY uq_users_username (username),
    UNIQUE KEY uq_users_email (email)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 2. Audit log: administrator, action, resource, timestamp
CREATE TABLE IF NOT EXISTS audit_logs (
    log_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT UNSIGNED NULL,
    username VARCHAR(64) NULL,
    action VARCHAR(64) NOT NULL,
    resource_type VARCHAR(60) NULL,
    resource_ref VARCHAR(150) NULL,
    detail TEXT NULL,
    ip_address VARCHAR(45) NULL,
    created_at DATETIME NULL DEFAULT NULL,
    KEY idx_audit_created (created_at),
    KEY idx_audit_action (action)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 3. Email / mobile / budget configuration (singleton row id=1)
CREATE TABLE IF NOT EXISTS notification_settings (
    id INT NOT NULL PRIMARY KEY,
    email_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    smtp_host VARCHAR(150) NULL,
    smtp_port INT NULL,
    smtp_user VARCHAR(150) NULL,
    smtp_password_encrypted VARCHAR(500) NULL,
    smtp_use_tls BOOLEAN NOT NULL DEFAULT TRUE,
    mail_from VARCHAR(150) NULL,
    mail_to VARCHAR(500) NULL,
    fcm_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    fcm_project_id VARCHAR(120) NULL,
    fcm_credentials_path VARCHAR(300) NULL,
    budget_monthly_usd BIGINT NULL,
    idle_cpu_threshold BIGINT NULL,
    idle_memory_threshold BIGINT NULL,
    idle_lookback_days INT NULL,
    updated_at DATETIME NULL DEFAULT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 4. Mobile devices registered for FCM push notifications
CREATE TABLE IF NOT EXISTS notification_devices (
    device_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    device_name VARCHAR(100) NOT NULL,
    platform VARCHAR(20) NOT NULL DEFAULT 'android',
    fcm_token VARCHAR(500) NOT NULL,
    user_id BIGINT UNSIGNED NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    last_sent_at DATETIME NULL,
    last_result VARCHAR(300) NULL,
    created_at DATETIME NULL DEFAULT NULL,
    UNIQUE KEY uq_fcm_token (fcm_token)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 5. Key/value application settings (budgets, sync regions, tracker...)
CREATE TABLE IF NOT EXISTS app_settings (
    setting_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    setting_key VARCHAR(100) NOT NULL,
    setting_value TEXT NULL,
    description VARCHAR(255) NULL,
    updated_at DATETIME NULL DEFAULT NULL,
    UNIQUE KEY uq_setting_key (setting_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 6. ML training history (honest record of every training attempt)
CREATE TABLE IF NOT EXISTS model_training_history (
    run_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    model_name VARCHAR(100) NOT NULL,
    model_version VARCHAR(50) NOT NULL DEFAULT 'v1',
    resource_id BIGINT UNSIGNED NULL,
    metric_name VARCHAR(50) NULL,
    train_samples BIGINT NULL,
    mae DECIMAL(12,6) NULL,
    r2_score DECIMAL(12,6) NULL,
    anomaly_rate DECIMAL(6,5) NULL,
    status ENUM('SUCCESS','FAILED','INSUFFICIENT_DATA') NOT NULL,
    message TEXT NULL,
    artifacts_path VARCHAR(255) NULL,
    trained_by VARCHAR(64) NULL,
    trained_at DATETIME NULL DEFAULT NULL,
    KEY idx_train_model (model_name, trained_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Seed the notification settings singleton only if missing.
INSERT INTO notification_settings (id, updated_at)
SELECT 1, NOW()
WHERE NOT EXISTS (SELECT 1 FROM notification_settings WHERE id = 1);
