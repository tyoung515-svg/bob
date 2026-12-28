-- Stream previews and completed replies share a message ID. Legacy assistant
-- messages continue to emit the original reply event.
CREATE OR REPLACE FUNCTION channel_capture_messages() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
 who TEXT;
 streaming TEXT := NEW.metadata->>'workflow_streaming';
BEGIN
 IF TG_OP='UPDATE' THEN
    IF OLD.metadata->>'workflow_streaming'='false' AND streaming='false' THEN RETURN NEW; END IF;
 END IF;
 SELECT owner INTO who FROM channel_follows WHERE conversation_id=NEW.conversation_id
    AND last_read>clock_timestamp()-interval '30 days';
 IF who IS NULL THEN RETURN NEW; END IF;
 INSERT INTO channel_events(owner,conversation_id,kind,source_id,payload)
 VALUES(who,NEW.conversation_id,'reply',NEW.id::text,
    CASE WHEN streaming IS NULL THEN '{}'::jsonb
         ELSE jsonb_build_object('workflow_streaming',streaming='true') END);
 RETURN NEW; EXCEPTION WHEN OTHERS THEN RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS channel_capture_update ON messages;
CREATE TRIGGER channel_capture_update AFTER UPDATE ON messages FOR EACH ROW
WHEN (NEW.role='assistant' AND NEW.content<>'' AND
      ROW(NEW.role,NEW.content,NEW.metadata->>'workflow_streaming') IS DISTINCT FROM
      ROW(OLD.role,OLD.content,OLD.metadata->>'workflow_streaming'))
EXECUTE FUNCTION channel_capture_messages();
