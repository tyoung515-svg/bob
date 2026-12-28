-- O1: approvals, questions and PC requests park after a short live wait.
-- ADDITIVE ONLY: new nullable columns (and one defaulted counter) plus partial
-- indexes. No existing column, constraint, trigger or row is changed, so code
-- from before this migration keeps working against the migrated schema.
-- Applied at every start, so it changes nothing when it is already in place.
-- Rollback (journal only; nothing else depends on these columns):
/*
DROP INDEX IF EXISTS builder_approvals_parked, chat_questions_parked, pc_requests_parked;
ALTER TABLE builder_approvals DROP COLUMN IF EXISTS parked_at, DROP COLUMN IF EXISTS resume_context,
  DROP COLUMN IF EXISTS park_outcome, DROP COLUMN IF EXISTS wake_due_at, DROP COLUMN IF EXISTS woken_at,
  DROP COLUMN IF EXISTS wake_attempts, DROP COLUMN IF EXISTS wake_error;
-- the same for chat_questions and pc_requests
*/
-- parked_at       when the live wait ended and the item parked (NULL: never parked)
-- resume_context  conversation, seat, model, request, tool call, args digest, scope, epoch
-- park_outcome    how a parked item ended: answered, allowed, denied, auto_denied, voided, ...
-- wake_due_at     a wake to the conversation is owed from this time (retried until sent)
-- woken_at        the wake event was queued; NULL with park_outcome set means still owed
-- wake_attempts   failed attempts to queue that wake; wake_error is the last reason
ALTER TABLE builder_approvals ADD COLUMN IF NOT EXISTS parked_at DOUBLE PRECISION;
ALTER TABLE builder_approvals ADD COLUMN IF NOT EXISTS resume_context JSONB;
ALTER TABLE builder_approvals ADD COLUMN IF NOT EXISTS park_outcome TEXT;
ALTER TABLE builder_approvals ADD COLUMN IF NOT EXISTS wake_due_at DOUBLE PRECISION;
ALTER TABLE builder_approvals ADD COLUMN IF NOT EXISTS woken_at DOUBLE PRECISION;
ALTER TABLE builder_approvals ADD COLUMN IF NOT EXISTS wake_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE builder_approvals ADD COLUMN IF NOT EXISTS wake_error TEXT;
CREATE INDEX IF NOT EXISTS builder_approvals_parked ON builder_approvals(lane,owner,parked_at)
  WHERE parked_at IS NOT NULL AND woken_at IS NULL;

ALTER TABLE chat_questions ADD COLUMN IF NOT EXISTS parked_at DOUBLE PRECISION;
ALTER TABLE chat_questions ADD COLUMN IF NOT EXISTS resume_context JSONB;
ALTER TABLE chat_questions ADD COLUMN IF NOT EXISTS park_outcome TEXT;
ALTER TABLE chat_questions ADD COLUMN IF NOT EXISTS wake_due_at DOUBLE PRECISION;
ALTER TABLE chat_questions ADD COLUMN IF NOT EXISTS woken_at DOUBLE PRECISION;
ALTER TABLE chat_questions ADD COLUMN IF NOT EXISTS wake_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE chat_questions ADD COLUMN IF NOT EXISTS wake_error TEXT;
CREATE INDEX IF NOT EXISTS chat_questions_parked ON chat_questions(user_id,parked_at)
  WHERE parked_at IS NOT NULL AND woken_at IS NULL;

ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS parked_at DOUBLE PRECISION;
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS resume_context JSONB;
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS park_outcome TEXT;
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS wake_due_at DOUBLE PRECISION;
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS woken_at DOUBLE PRECISION;
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS wake_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS wake_error TEXT;
CREATE INDEX IF NOT EXISTS pc_requests_parked ON pc_requests(parked_at)
  WHERE parked_at IS NOT NULL AND woken_at IS NULL;
