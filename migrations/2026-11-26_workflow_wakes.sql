-- A workflow wait and its card can settle in different transactions. Use the
-- wake scope lock so both writers serialize with the gateway's dispatch fence.
CREATE INDEX IF NOT EXISTS workflow_waits_card_wake
    ON workflow_waits (kind, record_id, owner) WHERE state = 'open';

CREATE OR REPLACE FUNCTION close_workflow_wait_wake(
    p_lane TEXT, p_owner TEXT, p_run TEXT, p_wait TEXT
) RETURNS VOID LANGUAGE plpgsql AS $$
DECLARE
    target RECORD;
    claimed UUID;
BEGIN
    SELECT e.* INTO target FROM agent_runs r JOIN conversation_wake_events e
      ON (e.lane, e.owner, e.conversation_id) =
         (r.lane, r.owner, (r.workflow_state->'run'->>'origin_conversation_id')::uuid)
    WHERE (e.lane, e.owner, e.source_kind, e.source_id) = (p_lane, p_owner, 'workflow', p_run)
      AND r.id = p_run
      AND e.source_key = 'workflow:' || p_run || ':wait:' || p_wait
      AND e.state IN ('pending', 'claimed');
    IF NOT FOUND THEN RETURN; END IF;

    PERFORM 1 FROM conversation_wake_state s
    WHERE (s.lane, s.owner, s.conversation_id) = (target.lane, target.owner, target.conversation_id)
    FOR UPDATE;

    UPDATE conversation_wake_events e SET state = 'suppressed', last_reason = 'wait_closed'
    WHERE (e.lane, e.owner, e.conversation_id, e.id) = (target.lane, target.owner, target.conversation_id, target.id)
      AND (e.state = 'pending' OR (e.state = 'claimed' AND EXISTS (
          SELECT FROM conversation_wake_turns t WHERE t.request_id = e.batch_request_id
            AND t.autonomous AND t.dispatched_at IS NULL
      )))
    RETURNING e.batch_request_id INTO claimed;

    -- The gateway will reject the stale batch at dispatch. Preserve its other
    -- events for the next batch instead of suppressing them with this wait.
    IF claimed IS NOT NULL THEN
        UPDATE conversation_wake_events e SET state = 'pending', batch_request_id = NULL, claimed_at = NULL
        WHERE (e.lane, e.owner, e.conversation_id) = (target.lane, target.owner, target.conversation_id)
          AND e.batch_request_id = claimed AND e.state = 'claimed';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION workflow_wait_wake_settled() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    -- Closing a notice is bookkeeping. It must never fail the write that settles the wait.
    BEGIN
        PERFORM close_workflow_wait_wake(NEW.lane, NEW.owner, NEW.run_id, NEW.id);
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'workflow wait wake not closed: %', SQLERRM;
    END;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION workflow_card_wake_settled() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    wait_row RECORD;
BEGIN
    FOR wait_row IN
        SELECT w.lane, w.owner, w.run_id, w.id FROM workflow_waits w
        WHERE w.kind = TG_ARGV[0] AND w.record_id = NEW.id AND w.state = 'open'
          AND w.view->>'conversation_id' = NEW.conversation_id::text
          AND w.owner = to_jsonb(NEW)->>TG_ARGV[1]
          AND (TG_ARGV[0] = 'question' OR w.lane = to_jsonb(NEW)->>'lane')
        ORDER BY w.lane, w.owner, w.run_id, w.id
    LOOP
        PERFORM close_workflow_wait_wake(wait_row.lane, wait_row.owner, wait_row.run_id, wait_row.id);
    END LOOP;
    RETURN NEW;
EXCEPTION WHEN OTHERS THEN
    -- The owner's decision on a card must never fail because a notice could not be closed.
    RAISE WARNING 'workflow card wake not closed: %', SQLERRM;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS workflow_wait_wake_settled ON workflow_waits;
CREATE TRIGGER workflow_wait_wake_settled AFTER UPDATE OF state ON workflow_waits
    FOR EACH ROW WHEN (OLD.state = 'open' AND NEW.state <> 'open')
    EXECUTE FUNCTION workflow_wait_wake_settled();

DROP TRIGGER IF EXISTS workflow_card_wake_settled ON builder_approvals;
CREATE TRIGGER workflow_card_wake_settled AFTER UPDATE OF state ON builder_approvals
    FOR EACH ROW WHEN (OLD.state = 'pending' AND NEW.state <> 'pending')
    EXECUTE FUNCTION workflow_card_wake_settled('approval', 'owner');

DROP TRIGGER IF EXISTS workflow_card_wake_settled ON chat_questions;
CREATE TRIGGER workflow_card_wake_settled AFTER UPDATE OF answer ON chat_questions
    FOR EACH ROW WHEN (OLD.answer IS NULL AND NEW.answer IS NOT NULL)
    EXECUTE FUNCTION workflow_card_wake_settled('question', 'user_id');
