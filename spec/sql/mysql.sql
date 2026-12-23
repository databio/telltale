-- telltale reference DDL, schema version 5, MySQL 8 / MariaDB 10.5+.
-- Tables are prefixed "telltale_" in the host database. Idempotent.
-- Timestamps are DATETIME(3) in UTC. JSON values are JSON columns.
CREATE TABLE IF NOT EXISTS telltale_event (
    id CHAR(36) NOT NULL PRIMARY KEY,
    app VARCHAR(64) NOT NULL,
    env VARCHAR(16) NOT NULL,
    ts DATETIME(3) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    code VARCHAR(100) NOT NULL,
    surface VARCHAR(8) NOT NULL,
    method VARCHAR(16) NULL,
    route VARCHAR(255) NULL,
    status SMALLINT NULL,
    duration_ms INT NULL,
    client_type VARCHAR(16) NOT NULL,
    client_name VARCHAR(100) NULL,
    client_version VARCHAR(50) NULL,
    actor VARCHAR(16) NULL,
    authenticated TINYINT(1) NOT NULL DEFAULT 0,
    message VARCHAR(500) NULL,
    detail JSON NULL,
    entity_type VARCHAR(64) NULL,
    entity_id VARCHAR(128) NULL,
    `release` VARCHAR(100) NULL,
    request_id VARCHAR(100) NULL,
    session VARCHAR(64) NULL,
    fingerprint CHAR(16) NOT NULL,
    KEY ix_tt_event_ts (ts),
    KEY ix_tt_event_fp (fingerprint, ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS telltale_rollup (
    app VARCHAR(64) NOT NULL,
    minute DATETIME NOT NULL,
    method VARCHAR(16) NOT NULL DEFAULT '',
    route VARCHAR(255) NOT NULL DEFAULT '',
    status_class CHAR(3) NOT NULL,
    surface VARCHAR(8) NOT NULL,
    client_type VARCHAR(16) NOT NULL,
    `count` INT UNSIGNED NOT NULL DEFAULT 0,
    error_count INT UNSIGNED NOT NULL DEFAULT 0,
    total_ms BIGINT UNSIGNED NOT NULL DEFAULT 0,
    max_ms INT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (app, minute, method, route, status_class, surface, client_type),
    KEY ix_tt_rollup_minute (minute)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS telltale_rollup_hour (
    app VARCHAR(64) NOT NULL,
    hour DATETIME NOT NULL,
    method VARCHAR(16) NOT NULL DEFAULT '',
    route VARCHAR(255) NOT NULL DEFAULT '',
    status_class CHAR(3) NOT NULL,
    surface VARCHAR(8) NOT NULL,
    client_type VARCHAR(16) NOT NULL,
    `count` INT UNSIGNED NOT NULL DEFAULT 0,
    error_count INT UNSIGNED NOT NULL DEFAULT 0,
    total_ms BIGINT UNSIGNED NOT NULL DEFAULT 0,
    max_ms INT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (app, hour, method, route, status_class, surface, client_type),
    KEY ix_tt_rollup_hour_hour (hour)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS telltale_feedback (
    id CHAR(36) NOT NULL PRIMARY KEY,
    app VARCHAR(64) NOT NULL,
    env VARCHAR(16) NOT NULL,
    ts DATETIME(3) NOT NULL,
    text_scrubbed TEXT NOT NULL,
    category VARCHAR(16) NULL,
    surface VARCHAR(8) NOT NULL,
    page VARCHAR(255) NULL,
    client_type VARCHAR(16) NOT NULL,
    client_name VARCHAR(100) NULL,
    client_version VARCHAR(50) NULL,
    actor VARCHAR(16) NULL,
    authenticated TINYINT(1) NOT NULL DEFAULT 0,
    contact VARCHAR(255) NULL,
    last_error CHAR(16) NULL,
    `release` VARCHAR(100) NULL,
    entity_type VARCHAR(64) NULL,
    entity_id VARCHAR(128) NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'new',
    external_ref VARCHAR(500) NULL,
    note VARCHAR(1000) NULL,
    sender_key VARCHAR(16) NULL,
    reply VARCHAR(1000) NULL,
    updated DATETIME(3) NULL,
    KEY ix_tt_fb_ts (ts),
    KEY ix_tt_fb_sender (app, sender_key, ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS telltale_grp (
    fingerprint CHAR(16) NOT NULL PRIMARY KEY,
    app VARCHAR(64) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    code VARCHAR(100) NOT NULL,
    method VARCHAR(16) NULL,
    route VARCHAR(255) NULL,
    first_seen DATETIME(3) NOT NULL,
    last_seen DATETIME(3) NOT NULL,
    `count` BIGINT UNSIGNED NOT NULL DEFAULT 0,
    client_types JSON NOT NULL,
    surfaces JSON NOT NULL,
    samples JSON NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'new',
    external_ref VARCHAR(500) NULL,
    note VARCHAR(1000) NULL,
    KEY ix_tt_grp_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS telltale_proposal (
    id CHAR(36) NOT NULL PRIMARY KEY,
    app VARCHAR(64) NOT NULL,
    created DATETIME(3) NOT NULL,
    updated DATETIME(3) NOT NULL,
    source VARCHAR(16) NOT NULL,
    dedupe_key VARCHAR(100) NOT NULL,
    title VARCHAR(200) NOT NULL,
    kind VARCHAR(24) NOT NULL,
    severity VARCHAR(8) NOT NULL,
    summary TEXT NULL,
    suggested_fix TEXT NULL,
    evidence JSON NOT NULL,
    issue_title VARCHAR(200) NULL,
    issue_body TEXT NULL,
    public_safe TINYINT(1) NOT NULL DEFAULT 0,
    gate_reasons JSON NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'new',
    external_ref VARCHAR(500) NULL,
    note VARCHAR(1000) NULL,
    seen_count INT NOT NULL DEFAULT 1,
    run_id VARCHAR(100) NULL,
    UNIQUE KEY ux_tt_proposal_dedupe (app, dedupe_key),
    KEY ix_tt_proposal_status (app, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS telltale_meta (
    k VARCHAR(64) NOT NULL PRIMARY KEY,
    v BIGINT NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO telltale_meta (k, v) VALUES ('version', 5) ON DUPLICATE KEY UPDATE v = VALUES(v);
