-- Applied at every start, so it changes nothing when it is already in place.
-- Rollback (journal only; source records are untouched):
/*
DROP TRIGGER IF EXISTS channel_capture_event ON messages;
DROP TRIGGER IF EXISTS channel_capture_update ON messages;
DROP FUNCTION IF EXISTS channel_capture_messages();
DROP TRIGGER IF EXISTS channel_capture_event ON chat_questions;
DROP TRIGGER IF EXISTS channel_capture_update ON chat_questions;
DROP FUNCTION IF EXISTS channel_capture_chat_questions();
DROP TRIGGER IF EXISTS channel_capture_event ON approvals;
DROP TRIGGER IF EXISTS channel_capture_update ON approvals;
DROP FUNCTION IF EXISTS channel_capture_approvals();
DROP TRIGGER IF EXISTS channel_capture_event ON builder_approvals;
DROP TRIGGER IF EXISTS channel_capture_update ON builder_approvals;
DROP FUNCTION IF EXISTS channel_capture_builder_approvals();
DROP TRIGGER IF EXISTS channel_capture_event ON agent_admission_intents;
DROP TRIGGER IF EXISTS channel_capture_update ON agent_admission_intents;
DROP FUNCTION IF EXISTS channel_capture_agent_admission_intents();
DROP TRIGGER IF EXISTS channel_capture_event ON agent_runs;
DROP TRIGGER IF EXISTS channel_capture_update ON agent_runs;
DROP FUNCTION IF EXISTS channel_capture_agent_runs();
DROP TRIGGER IF EXISTS channel_capture_event ON chat_work_receipts;
DROP TRIGGER IF EXISTS channel_capture_update ON chat_work_receipts;
DROP FUNCTION IF EXISTS channel_capture_chat_work_receipts();
DROP TRIGGER IF EXISTS channel_capture_event ON agent_flags;
DROP TRIGGER IF EXISTS channel_capture_update ON agent_flags;
DROP FUNCTION IF EXISTS channel_capture_agent_flags();
DROP TRIGGER IF EXISTS channel_capture_event ON job_proposals;
DROP TRIGGER IF EXISTS channel_capture_update ON job_proposals;
DROP FUNCTION IF EXISTS channel_capture_job_proposals();
DROP FUNCTION IF EXISTS channel_emit(text,text,text,text,jsonb);
DROP FUNCTION IF EXISTS channel_followed(text,text);
DROP FUNCTION IF EXISTS channel_result_summary(jsonb);
DROP FUNCTION IF EXISTS channel_number_events();
DROP TABLE IF EXISTS channel_events,channel_follows,channel_maintenance;
DROP SEQUENCE IF EXISTS channel_delivery_seq;
*/
CREATE OR REPLACE FUNCTION channel_result_summary(value JSONB) RETURNS JSONB LANGUAGE sql IMMUTABLE AS $$
 SELECT jsonb_build_object('status',value->>'status','summary',
    COALESCE(value->>'summary',value->'run'->'report'->>'summary',value->'receipt'->>'text',value->>'message'));
$$;
-- Delivery numbers are allocated only by readers, after source commit.
CREATE TABLE IF NOT EXISTS channel_events (
 id BIGSERIAL PRIMARY KEY, seq BIGINT, owner TEXT NOT NULL, conversation_id UUID NOT NULL,
 kind TEXT NOT NULL, source_id TEXT NOT NULL, payload JSONB NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX IF NOT EXISTS channel_events_delivery ON channel_events(seq);
CREATE INDEX IF NOT EXISTS channel_events_owner_conversation ON channel_events(owner,conversation_id,seq);
CREATE INDEX IF NOT EXISTS channel_events_pending ON channel_events(id) WHERE seq IS NULL;
CREATE INDEX IF NOT EXISTS channel_events_age ON channel_events(created_at);
CREATE SEQUENCE IF NOT EXISTS channel_delivery_seq;
-- The delivery counter only ever rises. It is never set from the table: after old events
-- are deleted, a counter reset from what is left would fall behind a phone's cursor.
CREATE TABLE IF NOT EXISTS channel_follows (
 conversation_id UUID PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
 owner TEXT NOT NULL, last_read TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS channel_follows_owner ON channel_follows(owner);
CREATE INDEX IF NOT EXISTS channel_follows_age ON channel_follows(last_read);
CREATE TABLE IF NOT EXISTS channel_maintenance(singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK(singleton),last_clean TIMESTAMPTZ NOT NULL);

-- Check membership before constructing any card payload. Invalid text is never cast.
CREATE OR REPLACE FUNCTION channel_followed(who TEXT,conv TEXT) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
 IF conv IS NULL OR conv !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN RETURN FALSE; END IF;
 RETURN EXISTS(SELECT 1 FROM channel_follows WHERE conversation_id=conv::uuid AND owner=who
    AND last_read>clock_timestamp()-interval '30 days');
 EXCEPTION WHEN OTHERS THEN RETURN FALSE;
END $$;
CREATE OR REPLACE FUNCTION channel_emit(who TEXT,conv TEXT,k TEXT,source TEXT,p JSONB)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
 -- Only the per-table capture functions call this, after channel_followed.
 IF conv IS NULL OR conv !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN RETURN; END IF;
 INSERT INTO channel_events(owner,conversation_id,kind,source_id,payload) VALUES(who,conv::uuid,k,source,p);
 EXCEPTION WHEN OTHERS THEN RETURN;
END $$;

CREATE OR REPLACE FUNCTION channel_number_events() RETURNS void LANGUAGE plpgsql AS $$
DECLARE pending RECORD;
BEGIN
 -- Reader-only lock; the UPDATE gets a fresh READ COMMITTED snapshot AFTER it.
 PERFORM pg_advisory_xact_lock(484821002);
 -- One at a time, in the order written: a run's "running" is never numbered after its "completed".
 FOR pending IN SELECT id FROM channel_events WHERE seq IS NULL ORDER BY id LOOP
  UPDATE channel_events SET seq=nextval('channel_delivery_seq') WHERE id=pending.id AND seq IS NULL;
 END LOOP;
 INSERT INTO channel_maintenance(singleton,last_clean) VALUES(TRUE,clock_timestamp())
 ON CONFLICT(singleton) DO UPDATE SET last_clean=EXCLUDED.last_clean
 WHERE channel_maintenance.last_clean < clock_timestamp()-interval '1 hour';
 IF FOUND THEN
  DELETE FROM channel_events WHERE created_at < clock_timestamp()-interval '14 days';
  DELETE FROM channel_follows WHERE last_read < clock_timestamp()-interval '30 days';
 END IF;
END $$;

CREATE OR REPLACE FUNCTION channel_capture_messages() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE who TEXT;
BEGIN
 SELECT owner INTO who FROM channel_follows WHERE conversation_id=NEW.conversation_id
    AND last_read>clock_timestamp()-interval '30 days';
 IF who IS NULL THEN RETURN NEW; END IF;
 INSERT INTO channel_events(owner,conversation_id,kind,source_id,payload)
 VALUES(who,NEW.conversation_id,'reply',NEW.id::text,'{}');
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='messages'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON messages FOR EACH ROW WHEN (NEW.role='assistant' AND NEW.content<>'') EXECUTE FUNCTION channel_capture_messages();
END IF; END $do$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_update' AND tgrelid='messages'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_update AFTER UPDATE ON messages FOR EACH ROW WHEN ((NEW.role='assistant' AND NEW.content<>'') AND (ROW(NEW.role,NEW.content) IS DISTINCT FROM ROW(OLD.role,OLD.content))) EXECUTE FUNCTION channel_capture_messages();
END IF; END $do$;

CREATE OR REPLACE FUNCTION channel_capture_chat_questions() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT channel_followed(NEW.user_id,NEW.conversation_id::text) THEN RETURN NEW; END IF;
 PERFORM channel_emit(NEW.user_id,NEW.conversation_id::text,'question',NEW.id,
 jsonb_build_object('summary',NEW.question,'choices',NEW.choices,'expires_at',NEW.expires_at,'status','pending'));
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='chat_questions'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON chat_questions FOR EACH ROW WHEN (NEW.answer IS NULL) EXECUTE FUNCTION channel_capture_chat_questions();
END IF; END $do$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_update' AND tgrelid='chat_questions'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_update AFTER UPDATE ON chat_questions FOR EACH ROW WHEN ((NEW.answer IS NULL) AND (ROW(NEW.question,NEW.choices,NEW.expires_at) IS DISTINCT FROM ROW(OLD.question,OLD.choices,OLD.expires_at))) EXECUTE FUNCTION channel_capture_chat_questions();
END IF; END $do$;

CREATE OR REPLACE FUNCTION channel_capture_approvals() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT channel_followed(NEW.user_id,NEW.conversation_id::text) THEN RETURN NEW; END IF;
 PERFORM channel_emit(NEW.user_id,NEW.conversation_id::text,'approval',NEW.id::text,
 jsonb_build_object('summary',NEW.action_type,'details',NEW.details,'status',NEW.status));
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='approvals'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON approvals FOR EACH ROW WHEN (NEW.status='pending') EXECUTE FUNCTION channel_capture_approvals();
END IF; END $do$;

CREATE OR REPLACE FUNCTION channel_capture_builder_approvals() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT channel_followed(NEW.owner,NEW.conversation_id::text) THEN RETURN NEW; END IF;
 PERFORM channel_emit(NEW.owner,NEW.conversation_id::text,'builder',NEW.id,
 jsonb_build_object('summary',NEW.summary,'details',NEW.detail,'expires_at',NEW.expires_at,'status',NEW.state,
 'execution_state',NEW.execution_state,'result',channel_result_summary(NEW.result),'app_only',NEW.payload->>'operation'='network_request'));
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='builder_approvals'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON builder_approvals FOR EACH ROW EXECUTE FUNCTION channel_capture_builder_approvals();
END IF; END $do$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_update' AND tgrelid='builder_approvals'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_update AFTER UPDATE ON builder_approvals FOR EACH ROW WHEN ((ROW(NEW.state,NEW.execution_state,NEW.result) IS DISTINCT FROM ROW(OLD.state,OLD.execution_state,OLD.result))) EXECUTE FUNCTION channel_capture_builder_approvals();
END IF; END $do$;

CREATE OR REPLACE FUNCTION channel_capture_agent_admission_intents() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p JSONB;
BEGIN
 p:=NEW.workflow_coverage->'proposal';
 IF NOT channel_followed(NEW.owner,p->>'origin_conversation_id') THEN RETURN NEW; END IF;
 PERFORM channel_emit(NEW.owner,p->>'origin_conversation_id','proposal',NEW.id,p);
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='agent_admission_intents'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON agent_admission_intents FOR EACH ROW WHEN (NEW.workflow_coverage->'proposal' IS NOT NULL) EXECUTE FUNCTION channel_capture_agent_admission_intents();
END IF; END $do$;

CREATE OR REPLACE FUNCTION channel_capture_agent_runs() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r JSONB; waits JSONB;
BEGIN
 r:=NEW.workflow_state->'run';
 IF NOT channel_followed(NEW.owner,COALESCE(r->>'origin_conversation_id',NEW.request->>'conversation_id')) THEN RETURN NEW; END IF;
 SELECT COALESCE(jsonb_agg(w),'[]'::jsonb) INTO waits FROM jsonb_array_elements(COALESCE(r->'needs_you','[]')) w WHERE w->>'state'='open';
 PERFORM channel_emit(NEW.owner,COALESCE(r->>'origin_conversation_id',NEW.request->>'conversation_id'),'run',NEW.id,
 jsonb_build_object('status',NEW.status,'reason',NEW.reason,'revision',NEW.revision,'needs_you',waits,
 'name',r->>'name','summary',r->'report'->>'summary',
 'next_step',CASE WHEN NEW.status='completed' THEN 'Read the result here or in the app.' ELSE 'Review this run in the app or use the run controls.' END));
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='agent_runs'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON agent_runs FOR EACH ROW EXECUTE FUNCTION channel_capture_agent_runs();
END IF; END $do$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_update' AND tgrelid='agent_runs'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_update AFTER UPDATE ON agent_runs FOR EACH ROW WHEN ((ROW(NEW.status,NEW.reason,NEW.workflow_state->'run'->'needs_you',NEW.workflow_state->'run'->'report'->>'summary') IS DISTINCT FROM ROW(OLD.status,OLD.reason,OLD.workflow_state->'run'->'needs_you',OLD.workflow_state->'run'->'report'->>'summary'))) EXECUTE FUNCTION channel_capture_agent_runs();
END IF; END $do$;

CREATE OR REPLACE FUNCTION channel_capture_chat_work_receipts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT channel_followed(NEW.user_id,NEW.conversation_id::text) THEN RETURN NEW; END IF;
 PERFORM channel_emit(NEW.user_id,NEW.conversation_id::text,'receipt',NEW.id::text,
    jsonb_build_object('tool',NEW.tool,'result',channel_result_summary(NEW.payload)));
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='chat_work_receipts'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON chat_work_receipts FOR EACH ROW WHEN (NEW.tool NOT IN ('workflows_propose','workflows.propose')) EXECUTE FUNCTION channel_capture_chat_work_receipts();
END IF; END $do$;

CREATE OR REPLACE FUNCTION channel_capture_agent_flags() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE conv TEXT;
BEGIN
 -- With no phones, stop after this single owner-index lookup.
 IF NOT EXISTS(SELECT 1 FROM channel_follows WHERE owner=NEW.owner AND last_read>clock_timestamp()-interval '30 days') THEN RETURN NEW; END IF;
 SELECT COALESCE(workflow_state->'run'->>'origin_conversation_id',request->>'conversation_id') INTO conv
 FROM agent_runs WHERE lane=NEW.lane AND owner=NEW.owner AND id=NEW.run_id;
 IF NOT channel_followed(NEW.owner,conv) THEN RETURN NEW; END IF;
 PERFORM channel_emit(NEW.owner,conv,'flag',NEW.id,jsonb_build_object('summary',NEW.cause,'run_id',NEW.run_id,'revision',NEW.revision,'status',NEW.status));
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='agent_flags'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON agent_flags FOR EACH ROW EXECUTE FUNCTION channel_capture_agent_flags();
END IF; END $do$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_update' AND tgrelid='agent_flags'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_update AFTER UPDATE ON agent_flags FOR EACH ROW WHEN ((ROW(NEW.status,NEW.cause) IS DISTINCT FROM ROW(OLD.status,OLD.cause))) EXECUTE FUNCTION channel_capture_agent_flags();
END IF; END $do$;

CREATE OR REPLACE FUNCTION channel_capture_job_proposals() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE conv TEXT;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM channel_follows WHERE owner=NEW.owner AND last_read>clock_timestamp()-interval '30 days') THEN RETURN NEW; END IF;
 SELECT COALESCE(r.workflow_state->'run'->>'origin_conversation_id',r.request->>'conversation_id') INTO conv
 FROM tool_jobs j JOIN agent_runs r ON (r.lane,r.owner,r.id)=(j.lane,j.owner,j.run_id)
 WHERE (j.lane,j.owner,j.id)=(NEW.lane,NEW.owner,NEW.job_id);
 IF NOT channel_followed(NEW.owner,conv) THEN RETURN NEW; END IF;
 PERFORM channel_emit(NEW.owner,conv,'job',NEW.job_id,NEW.payload||jsonb_build_object('proposal_digest',NEW.digest,'status','pending'));
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW; END $$;
DO $do$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='channel_capture_event' AND tgrelid='job_proposals'::regclass AND NOT tgisinternal) THEN
 CREATE TRIGGER channel_capture_event AFTER INSERT ON job_proposals FOR EACH ROW EXECUTE FUNCTION channel_capture_job_proposals();
END IF; END $do$;
