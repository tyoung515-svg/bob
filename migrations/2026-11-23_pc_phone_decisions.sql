-- The approval belongs to this immutable request. Native task grants stay local.
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS phone_decision JSONB;
