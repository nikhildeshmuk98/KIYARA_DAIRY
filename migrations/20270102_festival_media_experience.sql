-- KIYARA Dairy: Festival Media Experience
-- Additive migration only.
-- Does not modify existing customer, order, payment, stock or birthday tables.

CREATE TABLE IF NOT EXISTS festival_campaign_media (
    campaign_id BIGINT UNSIGNED NOT NULL,
    gif_url VARCHAR(2048) DEFAULT NULL,
    banner_url VARCHAR(2048) DEFAULT NULL,
    festival_message TEXT DEFAULT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (campaign_id),
    CONSTRAINT fk_festival_media_campaign
        FOREIGN KEY (campaign_id)
        REFERENCES festival_campaigns(id)
        ON DELETE RESTRICT
        ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_unicode_ci;
