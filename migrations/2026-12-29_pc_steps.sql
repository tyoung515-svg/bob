-- What the agent of a chat was last told about each PC step, and when the owner took the step back.
-- A step whose real state differs from `told` is named to the agent before its next reply.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
      WHERE table_schema=current_schema() AND table_name='pc_requests' AND column_name='told') THEN
    ALTER TABLE pc_requests ADD COLUMN told TEXT;
    -- Steps from before this column count as told; this runs once, not at every start.
    UPDATE pc_requests SET told=state||CASE WHEN state='unknown' AND receipt IS NOT NULL THEN '/result' ELSE '' END;
  END IF;
END $$;
ALTER TABLE pc_requests ADD COLUMN IF NOT EXISTS undone_at DOUBLE PRECISION;
CREATE INDEX IF NOT EXISTS pc_tasks_conversation ON pc_tasks(conversation_id);
CREATE INDEX IF NOT EXISTS pc_requests_created ON pc_requests(created_at);
