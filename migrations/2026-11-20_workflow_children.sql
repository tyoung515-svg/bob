-- Additive serial child ledger. No child is an agent_runs row.
CREATE TABLE IF NOT EXISTS workflow_children (
 lane TEXT NOT NULL, owner TEXT NOT NULL, run_id TEXT NOT NULL, id TEXT NOT NULL,
 ordinal INTEGER NOT NULL, stage_key TEXT NOT NULL, parent_step INTEGER NOT NULL,
 parent_child_id TEXT, depth INTEGER NOT NULL CHECK(depth > 0),
 unit_id TEXT NOT NULL, attempt BIGINT NOT NULL CHECK(attempt > 0),
 plan_revision BIGINT, task_digest TEXT NOT NULL, task_artifact_id TEXT,
 acceptance_digest TEXT, evidence_digest TEXT,
 agent_alias TEXT NOT NULL, face TEXT NOT NULL, binding JSONB NOT NULL,
 authority JSONB NOT NULL, authority_digest TEXT NOT NULL,
 grant_id TEXT NOT NULL, grant_revision BIGINT NOT NULL, generation BIGINT NOT NULL,
 allocation_id TEXT NOT NULL, allocation JSONB NOT NULL,
 workspace_handle TEXT, base_digest TEXT, result_digest TEXT,
 worker_execution_ids JSONB NOT NULL DEFAULT '[]', cleanup TEXT,
 state TEXT NOT NULL, reason TEXT, expires_at TIMESTAMPTZ NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(), started_at TIMESTAMPTZ,
 updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(), finished_at TIMESTAMPTZ,
 released_at TIMESTAMPTZ, wait_reserved BOOLEAN NOT NULL DEFAULT TRUE,
 output_artifact_id TEXT, output_digest TEXT,
 request_key TEXT NOT NULL, request_digest TEXT NOT NULL,
 spawn_receipt JSONB NOT NULL, terminal_receipt JSONB,
 job_attempts BIGINT NOT NULL DEFAULT 0, job_seconds_used DOUBLE PRECISION NOT NULL DEFAULT 0,
 job_seconds_held DOUBLE PRECISION NOT NULL DEFAULT 0,
 active_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
 PRIMARY KEY(lane,owner,run_id,id), UNIQUE(lane,owner,run_id,request_key),
 UNIQUE(lane,owner,run_id,stage_key,attempt),
 FOREIGN KEY(lane,owner,run_id,ordinal) REFERENCES agent_run_steps(lane,owner,run_id,ordinal),
 FOREIGN KEY(lane,owner,run_id,parent_step) REFERENCES agent_run_steps(lane,owner,run_id,ordinal),
 FOREIGN KEY(lane,owner,run_id,parent_child_id) REFERENCES workflow_children(lane,owner,run_id,id),
 FOREIGN KEY(lane,owner,run_id,allocation_id) REFERENCES agent_budget_allocations(lane,owner,run_id,id),
 CHECK(job_attempts >= 0 AND job_seconds_used >= 0 AND job_seconds_held >= 0 AND active_seconds >= 0)
);
CREATE INDEX IF NOT EXISTS workflow_children_stage ON workflow_children(lane,owner,run_id,ordinal);
ALTER TABLE worker_job_attempts ADD COLUMN IF NOT EXISTS workflow_child_id TEXT;
ALTER TABLE worker_job_attempts ADD COLUMN IF NOT EXISTS budget_hold_seconds DOUBLE PRECISION;
CREATE INDEX IF NOT EXISTS worker_job_child ON worker_job_attempts(lane,owner,run_id,workflow_child_id)
 WHERE workflow_child_id IS NOT NULL;
