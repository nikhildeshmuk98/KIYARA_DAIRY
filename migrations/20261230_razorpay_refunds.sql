-- KIYARA Razorpay Refund System
-- Production tables created and verified on 2026-12-30.

CREATE TABLE IF NOT EXISTS razorpay_refunds (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    order_id BIGINT UNSIGNED NOT NULL,
    payment_id BIGINT UNSIGNED NOT NULL,
    requested_by BIGINT UNSIGNED DEFAULT NULL,
    requested_amount DECIMAL(10,2) NOT NULL,
    currency CHAR(3) NOT NULL DEFAULT 'INR',
    status ENUM(
        'requested',
        'processing',
        'processed',
        'failed',
        'requires_review'
    ) NOT NULL DEFAULT 'requested',
    idempotency_key VARCHAR(100) NOT NULL,
    gateway_refund_id VARCHAR(150) DEFAULT NULL,
    gateway_status VARCHAR(50) DEFAULT NULL,
    failure_reason VARCHAR(1000) DEFAULT NULL,
    request_payload LONGTEXT DEFAULT NULL,
    response_payload LONGTEXT DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    processed_at DATETIME DEFAULT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_refund_payment (payment_id),
    UNIQUE KEY uq_refund_idempotency (idempotency_key),
    UNIQUE KEY uq_gateway_refund_id (gateway_refund_id),
    KEY idx_refund_order_status (order_id, status),
    KEY idx_refund_status_created (status, created_at),
    CONSTRAINT fk_refund_order
        FOREIGN KEY (order_id) REFERENCES orders(id),
    CONSTRAINT fk_refund_payment
        FOREIGN KEY (payment_id) REFERENCES payments(id),
    CONSTRAINT fk_refund_requester
        FOREIGN KEY (requested_by) REFERENCES users(id)
        ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS razorpay_webhook_events (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    event_id VARCHAR(150) NOT NULL,
    event_type VARCHAR(100) NOT NULL,
    processing_status ENUM(
        'received',
        'processed',
        'failed'
    ) NOT NULL DEFAULT 'received',
    payload LONGTEXT NOT NULL,
    failure_reason VARCHAR(1000) DEFAULT NULL,
    received_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    processed_at DATETIME DEFAULT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_razorpay_event_id (event_id),
    KEY idx_razorpay_event_status (processing_status, received_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_unicode_ci;
