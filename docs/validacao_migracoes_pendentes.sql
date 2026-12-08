BEGIN TRANSACTION;

-- Running upgrade d3f5a7b9c1e2 -> e4a6b8c0d2f3

CREATE TABLE revoked_tokens (
    id INTEGER NOT NULL IDENTITY, 
    jti VARCHAR(64) NOT NULL, 
    user_id INTEGER NULL, 
    expires_at DATETIMEOFFSET NOT NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_revoked_tokens PRIMARY KEY (id)
);

GO

CREATE UNIQUE INDEX ix_revoked_tokens_jti ON revoked_tokens (jti);

GO

CREATE INDEX ix_revoked_tokens_expires_at ON revoked_tokens (expires_at);

GO

UPDATE alembic_version SET version_num='e4a6b8c0d2f3' WHERE alembic_version.version_num = 'd3f5a7b9c1e2';

GO

-- Running upgrade e4a6b8c0d2f3 -> f5b7c9d1e3a4

CREATE TABLE task_items (
    id INTEGER NOT NULL IDENTITY, 
    task_id INTEGER NOT NULL, 
    ref VARCHAR(200) NOT NULL, 
    status VARCHAR(20) NOT NULL, 
    message VARCHAR(1000) NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_task_items PRIMARY KEY (id), 
    CONSTRAINT fk_task_items_task_id_tasks FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE CASCADE
);

GO

CREATE INDEX ix_task_items_task_id ON task_items (task_id);

GO

CREATE INDEX ix_task_items_status ON task_items (status);

GO

UPDATE alembic_version SET version_num='f5b7c9d1e3a4' WHERE alembic_version.version_num = 'e4a6b8c0d2f3';

GO

-- Running upgrade f5b7c9d1e3a4 -> a6c8e0f2b4d6

CREATE TABLE queue_items (
    id INTEGER NOT NULL IDENTITY, 
    automation_id INTEGER NOT NULL, 
    ref VARCHAR(200) NOT NULL, 
    payload TEXT NULL, 
    status VARCHAR(20) NOT NULL DEFAULT 'pending', 
    task_id INTEGER NULL, 
    attempts INTEGER NOT NULL DEFAULT '0', 
    message VARCHAR(1000) NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_queue_items PRIMARY KEY (id), 
    CONSTRAINT fk_queue_items_automation_id_automations FOREIGN KEY(automation_id) REFERENCES automations (id) ON DELETE CASCADE, 
    CONSTRAINT fk_queue_items_task_id_tasks FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE SET NULL
);

GO

CREATE INDEX ix_queue_items_automation_id ON queue_items (automation_id);

GO

CREATE INDEX ix_queue_items_status ON queue_items (status);

GO

CREATE INDEX ix_queue_items_task_id ON queue_items (task_id);

GO

UPDATE alembic_version SET version_num='a6c8e0f2b4d6' WHERE alembic_version.version_num = 'f5b7c9d1e3a4';

GO

-- Running upgrade a6c8e0f2b4d6 -> b7d9f1a3c5e7

CREATE TABLE runner_token_states (
    id INTEGER NOT NULL IDENTITY, 
    runner_id INTEGER NOT NULL, 
    previous_token_hash VARCHAR(255) NULL, 
    requested_at DATETIMEOFFSET NULL, 
    rotated_at DATETIMEOFFSET NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_runner_token_states PRIMARY KEY (id), 
    CONSTRAINT fk_runner_token_states_runner_id_runners FOREIGN KEY(runner_id) REFERENCES runners (id) ON DELETE CASCADE
);

GO

CREATE UNIQUE INDEX ix_runner_token_states_runner_id ON runner_token_states (runner_id);

GO

UPDATE alembic_version SET version_num='b7d9f1a3c5e7' WHERE alembic_version.version_num = 'a6c8e0f2b4d6';

GO

-- Running upgrade b7d9f1a3c5e7 -> c8e0f2a4b6d8

CREATE TABLE input_triggers (
    id INTEGER NOT NULL IDENTITY, 
    automation_id INTEGER NOT NULL, 
    kind VARCHAR(20) NOT NULL, 
    name VARCHAR(120) NOT NULL, 
    mailbox VARCHAR(200) NULL, 
    sender_contains VARCHAR(200) NULL, 
    subject_contains VARCHAR(200) NULL, 
    site_id VARCHAR(300) NULL, 
    folder_path VARCHAR(400) NULL, 
    active BIT NOT NULL DEFAULT 1, 
    cursor_at DATETIMEOFFSET NULL, 
    needs_task BIT NOT NULL DEFAULT 0, 
    last_checked_at DATETIMEOFFSET NULL, 
    last_error VARCHAR(500) NULL, 
    created_by INTEGER NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_input_triggers PRIMARY KEY (id), 
    CONSTRAINT fk_input_triggers_automation_id_automations FOREIGN KEY(automation_id) REFERENCES automations (id) ON DELETE CASCADE
);

GO

CREATE INDEX ix_input_triggers_automation_id ON input_triggers (automation_id);

GO

CREATE INDEX ix_input_triggers_active ON input_triggers (active);

GO

UPDATE alembic_version SET version_num='c8e0f2a4b6d8' WHERE alembic_version.version_num = 'b7d9f1a3c5e7';

GO

-- Running upgrade c8e0f2a4b6d8 -> d9f1a3c5e7b9

DELETE q FROM queue_items q
            WHERE q.status = 'pending' AND EXISTS (
                SELECT 1 FROM queue_items o
                WHERE o.automation_id = q.automation_id AND o.ref = q.ref
                  AND o.status IN ('pending','processing') AND o.id < q.id
            );

GO

CREATE UNIQUE INDEX uq_queue_items_open_ref ON queue_items (automation_id, ref) WHERE status IN ('pending','processing');

GO

UPDATE alembic_version SET version_num='d9f1a3c5e7b9' WHERE alembic_version.version_num = 'c8e0f2a4b6d8';

GO

-- Running upgrade d9f1a3c5e7b9 -> e0a2c4e6f8b1

CREATE TABLE credential_expirations (
    id INTEGER NOT NULL IDENTITY, 
    credential_id INTEGER NOT NULL, 
    expires_on DATETIME NOT NULL, 
    warn_days INTEGER NOT NULL DEFAULT '7', 
    notified_stage VARCHAR(10) NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_credential_expirations PRIMARY KEY (id), 
    CONSTRAINT fk_credential_expirations_credential_id_credentials FOREIGN KEY(credential_id) REFERENCES credentials (id) ON DELETE CASCADE
);

GO

CREATE UNIQUE INDEX ix_credential_expirations_credential_id ON credential_expirations (credential_id);

GO

UPDATE alembic_version SET version_num='e0a2c4e6f8b1' WHERE alembic_version.version_num = 'd9f1a3c5e7b9';

GO

-- Running upgrade e0a2c4e6f8b1 -> f1b3d5a7c9e2

CREATE TABLE background_heartbeats (
    id INTEGER NOT NULL IDENTITY, 
    service VARCHAR(60) NOT NULL, 
    host VARCHAR(120) NULL, 
    pid INTEGER NULL, 
    interval_seconds INTEGER NULL, 
    started_at DATETIMEOFFSET NULL, 
    last_attempt_at DATETIMEOFFSET NULL, 
    last_ok_at DATETIMEOFFSET NULL, 
    consecutive_failures INTEGER NOT NULL DEFAULT '0', 
    last_error VARCHAR(500) NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_background_heartbeats PRIMARY KEY (id)
);

GO

CREATE UNIQUE INDEX ix_background_heartbeats_service ON background_heartbeats (service);

GO

CREATE TABLE background_leases (
    id INTEGER NOT NULL IDENTITY, 
    name VARCHAR(60) NOT NULL, 
    holder VARCHAR(200) NOT NULL, 
    expires_at DATETIMEOFFSET NOT NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_background_leases PRIMARY KEY (id)
);

GO

CREATE UNIQUE INDEX ix_background_leases_name ON background_leases (name);

GO

UPDATE alembic_version SET version_num='f1b3d5a7c9e2' WHERE alembic_version.version_num = 'e0a2c4e6f8b1';

GO

-- Running upgrade f1b3d5a7c9e2 -> a2c4e6f8b0d3

CREATE TABLE auto_protections (
    id INTEGER NOT NULL IDENTITY, 
    kind VARCHAR(20) NOT NULL, 
    target_id INTEGER NOT NULL, 
    state VARCHAR(10) NOT NULL DEFAULT 'open', 
    opened_at DATETIMEOFFSET NOT NULL, 
    reason VARCHAR(500) NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_auto_protections PRIMARY KEY (id), 
    CONSTRAINT uq_auto_protections_kind_target UNIQUE (kind, target_id)
);

GO

CREATE INDEX ix_auto_protections_kind ON auto_protections (kind);

GO

UPDATE alembic_version SET version_num='a2c4e6f8b0d3' WHERE alembic_version.version_num = 'f1b3d5a7c9e2';

GO

-- Running upgrade a2c4e6f8b0d3 -> b3d5f7a9c1e4

CREATE TABLE api_token_scopes (
    id INTEGER NOT NULL IDENTITY, 
    token_id INTEGER NOT NULL, 
    scope VARCHAR(20) NOT NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_api_token_scopes PRIMARY KEY (id), 
    CONSTRAINT uq_api_token_scopes_token UNIQUE (token_id), 
    CONSTRAINT fk_api_token_scopes_token_id_api_tokens FOREIGN KEY(token_id) REFERENCES api_tokens (id) ON DELETE CASCADE
);

GO

CREATE INDEX ix_api_token_scopes_token_id ON api_token_scopes (token_id);

GO

UPDATE alembic_version SET version_num='b3d5f7a9c1e4' WHERE alembic_version.version_num = 'a2c4e6f8b0d3';

GO

-- Running upgrade b3d5f7a9c1e4 -> c4e6a8b0d2f5

CREATE TABLE runner_health_infos (
    id INTEGER NOT NULL IDENTITY, 
    runner_id INTEGER NOT NULL, 
    disk_free_gb FLOAT NULL, 
    disk_total_gb FLOAT NULL, 
    optional_flags VARCHAR(300) NULL, 
    worker_started_at VARCHAR(40) NULL, 
    reported_at DATETIMEOFFSET NOT NULL, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    updated_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    CONSTRAINT pk_runner_health_infos PRIMARY KEY (id), 
    CONSTRAINT uq_runner_health_infos_runner UNIQUE (runner_id), 
    CONSTRAINT fk_runner_health_infos_runner_id_runners FOREIGN KEY(runner_id) REFERENCES runners (id) ON DELETE CASCADE
);

GO

CREATE INDEX ix_runner_health_infos_runner_id ON runner_health_infos (runner_id);

GO

UPDATE alembic_version SET version_num='c4e6a8b0d2f5' WHERE alembic_version.version_num = 'b3d5f7a9c1e4';

GO

-- Running upgrade c4e6a8b0d2f5 -> d5f7b9c1e3a6

CREATE TABLE audit_events (
    id INTEGER NOT NULL IDENTITY, 
    created_at DATETIMEOFFSET NOT NULL DEFAULT sysdatetimeoffset(), 
    user_id INTEGER NULL, 
    user_login VARCHAR(100) NULL, 
    source VARCHAR(10) NOT NULL, 
    token_prefix VARCHAR(20) NULL, 
    method VARCHAR(8) NOT NULL, 
    path VARCHAR(400) NOT NULL, 
    entity VARCHAR(60) NULL, 
    entity_id INTEGER NULL, 
    entity_label VARCHAR(200) NULL, 
    action VARCHAR(60) NULL, 
    status_code INTEGER NULL, 
    ip VARCHAR(64) NULL, 
    user_agent VARCHAR(200) NULL, 
    detail TEXT NULL, 
    duration_ms INTEGER NULL, 
    CONSTRAINT pk_audit_events PRIMARY KEY (id)
);

GO

CREATE INDEX ix_audit_events_created_at ON audit_events (created_at);

GO

CREATE INDEX ix_audit_events_user_id_id ON audit_events (user_id, id);

GO

CREATE INDEX ix_audit_events_user_login ON audit_events (user_login);

GO

CREATE INDEX ix_audit_events_entity_id_id ON audit_events (entity, entity_id, id);

GO

UPDATE alembic_version SET version_num='d5f7b9c1e3a6' WHERE alembic_version.version_num = 'c4e6a8b0d2f5';

GO

-- Running upgrade d5f7b9c1e3a6 -> e6a8c0d2f4b7

ALTER TABLE task_telemetries ALTER COLUMN exit_code BIGINT NULL;

GO

UPDATE alembic_version SET version_num='e6a8c0d2f4b7' WHERE alembic_version.version_num = 'd5f7b9c1e3a6';

GO

COMMIT;

GO

