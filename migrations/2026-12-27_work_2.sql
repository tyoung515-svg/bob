-- Shared work. Every writer serializes on the owner's counter row.
CREATE TABLE IF NOT EXISTS work_revisions (
 lane text NOT NULL, owner text NOT NULL, revision bigint NOT NULL DEFAULT 0,
 PRIMARY KEY (lane,owner)
);
CREATE TABLE IF NOT EXISTS work_changes (
 change_id bigserial PRIMARY KEY, lane text NOT NULL, owner text NOT NULL, revision bigint NOT NULL,
 kind text NOT NULL, id text NOT NULL, before_item jsonb NOT NULL, after_item jsonb NOT NULL,
 author text NOT NULL, author_kind text NOT NULL, summary text NOT NULL, chat_id uuid,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(), UNIQUE(lane,owner,revision)
);
ALTER TABLE work_changes ADD COLUMN IF NOT EXISTS undoes bigint;
ALTER TABLE work_changes ADD COLUMN IF NOT EXISTS request_hash text;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS board_column text;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS archived_project_id uuid;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS board_position integer;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS board_revision bigint NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS work_tasks (
 lane text NOT NULL, owner text NOT NULL, id text NOT NULL, revision bigint NOT NULL,
 data jsonb NOT NULL, deleted boolean NOT NULL DEFAULT false, position integer,
 created_by jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY(lane,owner,id)
);
CREATE TABLE IF NOT EXISTS work_entries (LIKE work_tasks INCLUDING ALL);
CREATE TABLE IF NOT EXISTS work_library (LIKE work_tasks INCLUDING ALL);
ALTER TABLE work_library ADD COLUMN IF NOT EXISTS used_at timestamptz;
ALTER TABLE work_library ADD COLUMN IF NOT EXISTS picture jsonb;
CREATE TABLE IF NOT EXISTS work_entry_runs (
 lane text NOT NULL, owner text NOT NULL, entry_id text NOT NULL, date date NOT NULL,
 request jsonb, run_id text, proposal_id text,
 PRIMARY KEY(lane,owner,entry_id,date),
 FOREIGN KEY(lane,owner,entry_id) REFERENCES work_entries(lane,owner,id)
);
ALTER TABLE builder_approvals ADD COLUMN IF NOT EXISTS decided_at timestamptz;
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS ended_at timestamptz;
CREATE INDEX IF NOT EXISTS agent_runs_calendar ON agent_runs(lane,owner,created_at);
CREATE INDEX IF NOT EXISTS agent_runs_open ON agent_runs(lane,owner,created_at) WHERE ended_at IS NULL;
-- All execution controllers use the same terminal transition, including recovery.
CREATE OR REPLACE FUNCTION work_run_end() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.status IN ('completed','failed','stopped','cancelled','blocked','expired','unknown')
    AND (TG_OP='INSERT' OR OLD.status IS DISTINCT FROM NEW.status) THEN
   NEW.ended_at := COALESCE(NEW.ended_at,clock_timestamp());
 END IF;
 RETURN NEW;
END $$;
DO $$ BEGIN
 IF NOT EXISTS (SELECT FROM pg_trigger WHERE tgrelid='agent_runs'::regclass AND tgname='work_run_end') THEN
  CREATE TRIGGER work_run_end BEFORE INSERT OR UPDATE OF status ON agent_runs
  FOR EACH ROW EXECUTE FUNCTION work_run_end();
 END IF;
END $$;
