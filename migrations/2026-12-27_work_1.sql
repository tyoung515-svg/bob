ALTER TABLE conversations ADD COLUMN IF NOT EXISTS seen_at timestamptz DEFAULT now();
CREATE INDEX IF NOT EXISTS user_message_request_id
    ON messages (conversation_id, (metadata->>'request_id')) WHERE role='user';
ALTER TABLE conversation_owner_turn_queue
    ADD COLUMN IF NOT EXISTS position bigint,
    ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE conversation_wake_state ADD COLUMN IF NOT EXISTS wire_request_id text;
CREATE TABLE IF NOT EXISTS removed_messages (
    lane text NOT NULL, owner text NOT NULL, conversation_id uuid NOT NULL,
    request_id text NOT NULL, removed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (lane, owner, conversation_id, request_id),
    FOREIGN KEY (lane, owner, conversation_id)
        REFERENCES conversation_wake_state (lane, owner, conversation_id) ON DELETE CASCADE
);
