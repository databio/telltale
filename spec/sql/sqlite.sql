-- telltale reference DDL, schema version 5, SQLite.
-- Tables are prefixed "telltale_" in the host database. Idempotent.
-- Timestamps are ISO-8601 UTC strings ("2026-11-21T14:05:00Z"), so text order is time order.
-- JSON values (detail, client_types, surfaces, samples, evidence, gate_reasons) are stored as JSON text.

CREATE TABLE IF NOT EXISTS telltale_event (
    id VARCHAR PRIMARY KEY,
    app VARCHAR NOT NULL,
    env VARCHAR,
    ts VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    code VARCHAR,
    surface VARCHAR,
    method VARCHAR,
    route VARCHAR,
    status INTEGER,
    duration_ms INTEGER,
    client_type VARCHAR,
    client_name VARCHAR,
    client_version VARCHAR,
    actor VARCHAR,
    authenticated BOOLEAN,
    message TEXT,
    detail TEXT,
    entity_type VARCHAR,
    entity_id VARCHAR,
    release VARCHAR,
    request_id VARCHAR,
    session VARCHAR,
    fingerprint VARCHAR NOT NULL
);
CREATE INDEX IF NOT EXISTS telltale_event_app_ts ON telltale_event (app, ts);
CREATE INDEX IF NOT EXISTS telltale_event_fp ON telltale_event (fingerprint);

CREATE TABLE IF NOT EXISTS telltale_rollup (
    app VARCHAR NOT NULL,
    minute VARCHAR NOT NULL,
    method VARCHAR NOT NULL,
    route VARCHAR NOT NULL,
    status_class VARCHAR NOT NULL,
    surface VARCHAR NOT NULL,
    client_type VARCHAR NOT NULL,
    count INTEGER NOT NULL,
    error_count INTEGER NOT NULL,
    total_ms INTEGER NOT NULL,
    max_ms INTEGER NOT NULL,
    PRIMARY KEY (app, minute, method, route, status_class, surface, client_type)
);

CREATE TABLE IF NOT EXISTS telltale_rollup_hour (
    app VARCHAR NOT NULL,
    hour VARCHAR NOT NULL,
    method VARCHAR NOT NULL,
    route VARCHAR NOT NULL,
    status_class VARCHAR NOT NULL,
    surface VARCHAR NOT NULL,
    client_type VARCHAR NOT NULL,
    count INTEGER NOT NULL,
    error_count INTEGER NOT NULL,
    total_ms INTEGER NOT NULL,
    max_ms INTEGER NOT NULL,
    PRIMARY KEY (app, hour, method, route, status_class, surface, client_type)
);

CREATE TABLE IF NOT EXISTS telltale_feedback (
    id VARCHAR PRIMARY KEY,
    app VARCHAR NOT NULL,
    env VARCHAR,
    ts VARCHAR NOT NULL,
    text_scrubbed TEXT,
    category VARCHAR,
    surface VARCHAR,
    page VARCHAR,
    client_type VARCHAR,
    client_name VARCHAR,
    client_version VARCHAR,
    actor VARCHAR,
    authenticated BOOLEAN,
    contact VARCHAR,
    last_error VARCHAR,
    release VARCHAR,
    entity_type VARCHAR,
    entity_id VARCHAR,
    status VARCHAR NOT NULL,
    external_ref VARCHAR,
    note TEXT,
    sender_key VARCHAR,
    reply TEXT,
    updated VARCHAR
);
CREATE INDEX IF NOT EXISTS telltale_feedback_app_ts ON telltale_feedback (app, ts);
CREATE INDEX IF NOT EXISTS telltale_feedback_app_sender_ts ON telltale_feedback (app, sender_key, ts);

CREATE TABLE IF NOT EXISTS telltale_grp (
    fingerprint VARCHAR PRIMARY KEY,
    app VARCHAR NOT NULL,
    kind VARCHAR,
    code VARCHAR,
    method VARCHAR,
    route VARCHAR,
    first_seen VARCHAR,
    last_seen VARCHAR,
    count INTEGER NOT NULL,
    client_types TEXT,
    surfaces TEXT,
    samples TEXT,
    status VARCHAR NOT NULL,
    external_ref VARCHAR,
    note TEXT
);
CREATE INDEX IF NOT EXISTS telltale_grp_app_status ON telltale_grp (app, status);

CREATE TABLE IF NOT EXISTS telltale_proposal (
    id VARCHAR PRIMARY KEY,
    app VARCHAR NOT NULL,
    created VARCHAR NOT NULL,
    updated VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    dedupe_key VARCHAR NOT NULL,
    title VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    severity VARCHAR NOT NULL,
    summary TEXT,
    suggested_fix TEXT,
    evidence TEXT NOT NULL,
    issue_title VARCHAR,
    issue_body TEXT,
    public_safe BOOLEAN NOT NULL,
    gate_reasons TEXT NOT NULL,
    status VARCHAR NOT NULL,
    external_ref VARCHAR,
    note TEXT,
    seen_count INTEGER NOT NULL,
    run_id VARCHAR,
    CONSTRAINT proposal_app_dedupe UNIQUE (app, dedupe_key)
);
CREATE INDEX IF NOT EXISTS telltale_proposal_app_status ON telltale_proposal (app, status);

CREATE TABLE IF NOT EXISTS telltale_meta (
    "key" VARCHAR PRIMARY KEY,
    value VARCHAR
);
INSERT INTO telltale_meta ("key", value) VALUES ('version', '5')
    ON CONFLICT ("key") DO UPDATE SET value = EXCLUDED.value;
