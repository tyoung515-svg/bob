CREATE TABLE IF NOT EXISTS owner_looks (
    lane text NOT NULL,
    owner text NOT NULL,
    revision bigint NOT NULL,
    patch jsonb NOT NULL,
    -- The preceding revision may be pruned independently of this one.
    before_patch jsonb NOT NULL,
    author text NOT NULL,
    author_kind text NOT NULL CHECK (author_kind IN ('human', 'agent')),
    note text NOT NULL,
    summary text NOT NULL,
    undoes bigint,
    saved_name text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (lane, owner, revision)
);
CREATE INDEX IF NOT EXISTS owner_looks_prune ON owner_looks
    (lane, owner, author_kind, revision DESC) WHERE saved_name IS NULL;
