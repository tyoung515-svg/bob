-- Native authority stays on Windows. Store commands and short-lived reports of native state.
CREATE TABLE IF NOT EXISTS pc_mode_reports (
 lane TEXT NOT NULL, owner TEXT NOT NULL, credential_epoch BIGINT NOT NULL,
 observed_at DOUBLE PRECISION NOT NULL, native_state JSONB NOT NULL,
 PRIMARY KEY(lane,owner)
);
CREATE TABLE IF NOT EXISTS pc_mode_decisions (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES pc_tasks(id),
 mode TEXT NOT NULL CHECK(mode IN ('approve','auto','yolo','off')),
 folder TEXT, origin JSONB NOT NULL, native_session TEXT NOT NULL, native_revision BIGINT NOT NULL,
 created_at DOUBLE PRECISION NOT NULL, expires_at DOUBLE PRECISION NOT NULL,
 confirmed_at DOUBLE PRECISION,
 status TEXT NOT NULL CHECK(status IN ('confirm','pending','applied','refused','cancelled','expired'))
);
CREATE INDEX IF NOT EXISTS pc_mode_decision_queue ON pc_mode_decisions(task_id,status,created_at DESC);
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS pc_phone_origin JSONB;

CREATE TABLE IF NOT EXISTS pc_phone_follows (
 owner TEXT NOT NULL, conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
 pairing_generation TEXT NOT NULL, last_read TIMESTAMPTZ NOT NULL,
 PRIMARY KEY(owner,conversation_id,pairing_generation)
);
CREATE INDEX IF NOT EXISTS pc_phone_follows_age ON pc_phone_follows(last_read);
