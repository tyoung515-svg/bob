CREATE TABLE IF NOT EXISTS conversation_wake_state (
    lane TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    project_id UUID,
    credential_epoch BIGINT NOT NULL CHECK (credential_epoch >= 0),
    policy_epoch BIGINT NOT NULL DEFAULT 0,
    waking TEXT NOT NULL DEFAULT 'on' CHECK (waking IN ('on', 'off')),
    pause_reason TEXT,
    last_owner_at TIMESTAMPTZ,
    owner_activity_epoch BIGINT NOT NULL DEFAULT 0,
    available_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    active_request_id UUID,
    generation BIGINT NOT NULL DEFAULT 0,
    heartbeat_at TIMESTAMPTZ,
    session_fence UUID,
    PRIMARY KEY (lane, owner, conversation_id),
    CHECK ((waking = 'off') = (pause_reason IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS conversation_wake_timers (
    lane TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation_id UUID NOT NULL,
    id UUID NOT NULL,
    creator_ref TEXT NOT NULL,
    credential_epoch BIGINT NOT NULL,
    policy_epoch BIGINT NOT NULL,
    request_key TEXT NOT NULL,
    request_digest TEXT NOT NULL CHECK (length(request_digest) = 64),
    note TEXT NOT NULL,
    note_limit_bytes BIGINT NOT NULL CHECK (note_limit_bytes > 0),
    first_due_at TIMESTAMPTZ NOT NULL,
    next_due_at TIMESTAMPTZ,
    every_seconds BIGINT CHECK (every_seconds >= 30),
    until_at TIMESTAMPTZ,
    max_fires BIGINT CHECK (max_fires > 0),
    run_kind TEXT CHECK (run_kind IN ('workflow', 'durable_run')),
    run_id TEXT,
    occurrence_index BIGINT NOT NULL DEFAULT 0 CHECK (occurrence_index >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    last_fired_at TIMESTAMPTZ,
    state TEXT NOT NULL CHECK (state IN ('scheduled', 'paused', 'staged', 'finished', 'cancelled', 'retired')),
    reason TEXT,
    PRIMARY KEY (lane, owner, conversation_id, id),
    UNIQUE (lane, owner, conversation_id, request_key),
    FOREIGN KEY (lane, owner, conversation_id)
        REFERENCES conversation_wake_state(lane, owner, conversation_id) ON DELETE CASCADE,
    CHECK ((run_kind IS NULL) = (run_id IS NULL)),
    CHECK ((every_seconds IS NOT NULL) = (until_at IS NOT NULL OR max_fires IS NOT NULL OR run_id IS NOT NULL)),
    CHECK ((state IN ('scheduled', 'paused')) = (next_due_at IS NOT NULL)),
    CHECK (octet_length(note) BETWEEN 1 AND note_limit_bytes)
);
CREATE INDEX IF NOT EXISTS conversation_wake_timers_due
    ON conversation_wake_timers (lane, next_due_at, id) WHERE state = 'scheduled';
CREATE INDEX IF NOT EXISTS conversation_wake_timers_list
    ON conversation_wake_timers (lane, owner, conversation_id, created_at, id);

-- Keep event keys and terminal turn receipts through source replay and conversation deletion.
CREATE TABLE IF NOT EXISTS conversation_wake_events (
    lane TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation_id UUID NOT NULL,
    id UUID NOT NULL,
    credential_epoch BIGINT NOT NULL,
    source_key TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_revision BIGINT NOT NULL CHECK (source_revision >= 0),
    refs JSONB NOT NULL CHECK (jsonb_typeof(refs) = 'object'),
    summary TEXT NOT NULL,
    timer_id UUID,
    happened_at TIMESTAMPTZ NOT NULL,
    due_at TIMESTAMPTZ NOT NULL,
    queued_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    scheduled_at TIMESTAMPTZ,
    skipped_ticks BIGINT NOT NULL DEFAULT 0 CHECK (skipped_ticks >= 0),
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'claimed', 'consumed', 'suppressed')),
    batch_request_id UUID,
    claimed_at TIMESTAMPTZ,
    retry_at TIMESTAMPTZ,
    attempts BIGINT NOT NULL DEFAULT 0,
    last_reason TEXT,
    PRIMARY KEY (lane, owner, conversation_id, id),
    UNIQUE (lane, owner, conversation_id, source_key),
    CHECK ((timer_id IS NULL) = (scheduled_at IS NULL)),
    CHECK (state <> 'claimed' OR batch_request_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS conversation_wake_events_due
    ON conversation_wake_events (lane, (GREATEST(due_at, queued_at, retry_at)), id)
    WHERE state = 'pending';
CREATE INDEX IF NOT EXISTS conversation_wake_events_pending
    ON conversation_wake_events (lane, owner, conversation_id, (GREATEST(due_at, queued_at, retry_at)), id)
    WHERE state = 'pending';
CREATE UNIQUE INDEX IF NOT EXISTS conversation_wake_events_pending_timer
    ON conversation_wake_events (lane, owner, conversation_id, timer_id)
    WHERE timer_id IS NOT NULL AND state = 'pending';

CREATE TABLE IF NOT EXISTS conversation_wake_turns (
    request_id UUID PRIMARY KEY,
    lane TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation_id UUID NOT NULL,
    credential_epoch BIGINT NOT NULL,
    policy_epoch BIGINT NOT NULL,
    owner_activity_epoch BIGINT NOT NULL,
    generation BIGINT NOT NULL,
    session_fence UUID NOT NULL,
    trigger_ids UUID[] NOT NULL CHECK (cardinality(trigger_ids) > 0),
    reason TEXT NOT NULL,
    outcome TEXT NOT NULL DEFAULT 'claimed' CHECK (outcome IN ('claimed', 'replied', 'interrupted', 'failed', 'suppressed')),
    autonomous BOOLEAN NOT NULL,
    charged BOOLEAN NOT NULL DEFAULT FALSE,
    started_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    dispatched_at TIMESTAMPTZ,
    settled_at TIMESTAMPTZ,
    note_message_id UUID NOT NULL UNIQUE,
    reply_message_id UUID NOT NULL UNIQUE,
    failure_reason TEXT,
    UNIQUE (lane, owner, conversation_id, generation),
    CHECK ((outcome = 'claimed') = (settled_at IS NULL)),
    CHECK (NOT charged OR (autonomous AND dispatched_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS conversation_wake_turns_autonomous_starts
    ON conversation_wake_turns (lane, owner, conversation_id, owner_activity_epoch, dispatched_at)
    WHERE charged;
