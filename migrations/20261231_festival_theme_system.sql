-- KIYARA Dairy: Festival Theme Experience
-- Additive migration only.
-- Does not alter existing users, birthday, orders, payments or stock tables.
-- Existing customers are NOT automatically opted in to promotional emails.

CREATE TABLE IF NOT EXISTS festival_campaigns (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    festival_key VARCHAR(60) NOT NULL,
    festival_name VARCHAR(120) NOT NULL,
    theme_key VARCHAR(60) NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    status ENUM('draft','active','completed','cancelled')
        NOT NULL DEFAULT 'draft',
    priority SMALLINT NOT NULL DEFAULT 100,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_festival_campaign_dates (status, start_date, end_date),
    KEY idx_festival_campaign_priority (priority, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS festival_email_preferences (
    user_id BIGINT UNSIGNED NOT NULL,
    consent_status ENUM('not_consented','consented','unsubscribed')
        NOT NULL DEFAULT 'not_consented',
    consent_source VARCHAR(80) DEFAULT NULL,
    consent_at DATETIME DEFAULT NULL,
    unsubscribed_at DATETIME DEFAULT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id),
    KEY idx_festival_email_consent (consent_status),
    CONSTRAINT fk_festival_email_preference_user
        FOREIGN KEY (user_id) REFERENCES users(id)
        ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS festival_email_deliveries (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    campaign_id BIGINT UNSIGNED NOT NULL,
    user_id BIGINT UNSIGNED NOT NULL,
    customer_name_snapshot VARCHAR(120) NOT NULL,
    email_snapshot VARCHAR(255) NOT NULL,
    status ENUM('pending','sending','sent','failed','skipped')
        NOT NULL DEFAULT 'pending',
    attempt_count INT UNSIGNED NOT NULL DEFAULT 0,
    next_attempt_at DATETIME DEFAULT NULL,
    sent_at DATETIME DEFAULT NULL,
    last_error TEXT DEFAULT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_festival_delivery_campaign_user (campaign_id, user_id),
    KEY idx_festival_delivery_retry (status, next_attempt_at),
    CONSTRAINT fk_festival_delivery_campaign
        FOREIGN KEY (campaign_id) REFERENCES festival_campaigns(id)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_festival_delivery_user
        FOREIGN KEY (user_id) REFERENCES users(id)
        ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
