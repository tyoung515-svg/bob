ALTER TABLE conversation_wake_state
    ADD COLUMN IF NOT EXISTS gateway_id UUID,
    ADD COLUMN IF NOT EXISTS supersede_requested BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS conversation_wake_state_active
    ON conversation_wake_state (lane, conversation_id) WHERE active_request_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS conversation_owner_turn_queue (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lane TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation_id UUID NOT NULL,
    request_id UUID NOT NULL UNIQUE,
    gateway_id UUID NOT NULL,
    credential_epoch BIGINT NOT NULL,
    project_id UUID,
    frame JSONB NOT NULL,
    caller JSONB NOT NULL,
    FOREIGN KEY (lane, owner, conversation_id)
        REFERENCES conversation_wake_state (lane, owner, conversation_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS conversation_owner_turn_queue_scope
    ON conversation_owner_turn_queue (lane, owner, conversation_id, id);
