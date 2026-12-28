CREATE TABLE IF NOT EXISTS phone_doors (
    lane text NOT NULL, owner text NOT NULL, endpoint_id text NOT NULL,
    relays text[] NOT NULL, PRIMARY KEY (lane, owner)
);
CREATE TABLE IF NOT EXISTS phone_invites (
    id bigserial PRIMARY KEY, lane text NOT NULL, owner text NOT NULL,
    server_key text NOT NULL, secret_hash bytea NOT NULL UNIQUE,
    role text NOT NULL CHECK (role IN ('approve','chat')),
    expires_at timestamptz NOT NULL, used_at timestamptz
);
CREATE TABLE IF NOT EXISTS phone_devices (
    id bigint PRIMARY KEY CHECK (id > 0 AND id < 9007199254740992),
    lane text NOT NULL, owner text NOT NULL, endpoint_id text NOT NULL,
    name text NOT NULL, role text NOT NULL CHECK (role IN ('approve','chat')),
    added_at timestamptz NOT NULL DEFAULT now(), last_seen_at timestamptz,
    removed_at timestamptz, allowed_at timestamptz, digits text
);
-- Keep removed, formerly approved keys revoked. Expired waiting requests may retry.
CREATE UNIQUE INDEX IF NOT EXISTS phone_live_key ON phone_devices(lane,owner,endpoint_id)
    WHERE removed_at IS NULL OR allowed_at IS NOT NULL;
