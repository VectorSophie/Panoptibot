-- Spec 2, section 7: corrections. One function applies an accepted correction, for the bot when an admin decides and
-- for the job after every run. Corrections name message ids, so they survive reruns and rebuilds: they pin the
-- assignments they touch (the assigner and rebuilds never change a pinned assignment), write lineage, and mark the
-- touched conversations' text stale. Only accepted corrections apply; the GPU-host role can propose, never accept.
ALTER TABLE analysis.conversations ADD COLUMN coherent_size integer;   -- size when an admin marked it checked
ALTER TABLE analysis.audits
    ADD COLUMN kind text NOT NULL DEFAULT 'coherence' CHECK (kind IN ('coherence', 'fragment')),
    ADD COLUMN size integer,                                              -- members when audited
    ADD COLUMN other_id bigint REFERENCES analysis.conversations (id) ON DELETE CASCADE;  -- fragment: the earlier one
ALTER TABLE analysis.audits DROP CONSTRAINT audits_verdict_check;
ALTER TABLE analysis.audits ADD CONSTRAINT audits_verdict_check
    CHECK (verdict IN ('coherent', 'over_merged', 'unclear', 'fragmented', 'separate'));
CREATE INDEX corrections_status ON analysis.corrections (status);
CREATE INDEX assignments_pinned ON analysis.assignments (pinned_by) WHERE pinned_by IS NOT NULL;

-- every message id named in a correction's args
CREATE FUNCTION analysis.correction_ids(args jsonb) RETURNS bigint[]
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
    SELECT COALESCE(array_agg(DISTINCT (v #>> '{}')::bigint), '{}')
    FROM jsonb_path_query(args, 'strict $.** ? (@.type() == "number")') v
$$;

CREATE FUNCTION analysis.conversation_of(mid bigint) RETURNS bigint
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT conversation_id FROM analysis.assignments WHERE message_id = mid
$$;

-- a conversation's derived structure must be recomputed: text, subtopics and run relations
CREATE FUNCTION analysis.touch_conversation(conv bigint) RETURNS void
LANGUAGE sql SET search_path = pg_catalog AS $$
    UPDATE analysis.conversations SET text_stale = true, updated_at = now() WHERE id = conv;
    DELETE FROM analysis.subtopics WHERE conversation_id = conv;
    DELETE FROM analysis.relations WHERE origin = 'run' AND conv IN (a_id, b_id);
$$;

-- retire a conversation left without members, pointing to where they went
CREATE FUNCTION analysis.retire_if_empty(old bigint, successor bigint, how text, cid bigint) RETURNS boolean
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    PERFORM analysis.touch_conversation(old);
    IF EXISTS (SELECT 1 FROM analysis.assignments WHERE conversation_id = old) THEN
        RETURN false;
    END IF;
    UPDATE analysis.conversations SET status = 'retired', text_stale = false, updated_at = now() WHERE id = old;
    INSERT INTO analysis.lineage (conversation_id, predecessor_id, kind, correction_id)
    VALUES (successor, old, how, cid) ON CONFLICT DO NOTHING;
    RETURN true;
END $$;

CREATE FUNCTION analysis.apply_correction(cid bigint) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    c analysis.corrections;
    ca bigint;
    cb bigint;
    target bigint;
    fresh bigint;
    named bigint[];
    moving bigint[];
    sources bigint[];
    s bigint;
BEGIN
    SELECT * INTO c FROM analysis.corrections WHERE id = cid FOR UPDATE;
    IF c.id IS NULL OR c.status <> 'accepted' THEN
        RETURN 'not_accepted';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.v_messages WHERE id = ANY(analysis.correction_ids(c.args))) THEN
        UPDATE analysis.corrections SET status = 'obsolete' WHERE id = cid;
        RETURN 'obsolete';
    END IF;

    IF c.op = 'merge' THEN
        ca := analysis.conversation_of((c.args ->> 'a')::bigint);
        cb := analysis.conversation_of((c.args ->> 'b')::bigint);
        IF ca IS NULL OR cb IS NULL OR ca = cb THEN
            RETURN 'noop';
        END IF;
        IF (SELECT count(DISTINCT container_id) FROM analysis.conversations WHERE id IN (ca, cb)) > 1 THEN
            RAISE EXCEPTION 'merge across containers' USING ERRCODE = 'check_violation';
        END IF;
        -- the later-starting conversation is retired into the earlier one
        SELECT conversation_id INTO target FROM analysis.assignments
        WHERE conversation_id IN (ca, cb) ORDER BY message_id LIMIT 1;
        s := CASE WHEN target = ca THEN cb ELSE ca END;
        UPDATE analysis.assignments SET conversation_id = target
        WHERE conversation_id = s AND (pinned_by IS NULL OR pinned_by <= cid);
        UPDATE analysis.assignments SET pinned_by = cid
        WHERE conversation_id = target AND (pinned_by IS NULL OR pinned_by < cid);
        PERFORM analysis.retire_if_empty(s, target, 'merge', cid);
        PERFORM analysis.touch_conversation(target);

    ELSIF c.op = 'split' THEN
        ca := analysis.conversation_of((c.args ->> 'member')::bigint);
        moving := ARRAY(
            SELECT message_id FROM analysis.assignments
            WHERE conversation_id = ca AND message_id <> (c.args ->> 'member')::bigint
              AND (pinned_by IS NULL OR pinned_by <= cid)
              AND message_id IN (SELECT jsonb_array_elements_text(c.args -> 'leaving')::bigint));
        IF ca IS NULL OR cardinality(moving) = 0 THEN
            RETURN 'noop';
        END IF;
        INSERT INTO analysis.conversations (container_id, text_stale)
        SELECT container_id, true FROM analysis.conversations WHERE id = ca RETURNING id INTO fresh;
        UPDATE analysis.assignments SET conversation_id = fresh, pinned_by = cid WHERE message_id = ANY(moving);
        UPDATE analysis.assignments SET pinned_by = cid
        WHERE conversation_id = ca AND (pinned_by IS NULL OR pinned_by < cid);
        INSERT INTO analysis.lineage (conversation_id, predecessor_id, kind, correction_id)
        VALUES (fresh, ca, 'split', cid);
        PERFORM analysis.touch_conversation(ca);
        PERFORM analysis.touch_conversation(fresh);

    ELSIF c.op = 'move' THEN
        target := analysis.conversation_of((c.args ->> 'target')::bigint);
        named := ARRAY(SELECT jsonb_array_elements_text(c.args -> 'messages')::bigint);
        IF target IS NULL THEN
            RETURN 'noop';
        END IF;
        -- membership is channel-local: messages of other containers are never moved
        SELECT array_agg(a.message_id), array_agg(DISTINCT a.conversation_id) INTO moving, sources
        FROM analysis.assignments a
        JOIN analysis.conversations k ON k.id = a.conversation_id
        JOIN analysis.conversations t ON t.id = target AND t.container_id = k.container_id
        WHERE a.message_id = ANY(named) AND a.conversation_id <> target
          AND (a.pinned_by IS NULL OR a.pinned_by <= cid);
        UPDATE analysis.assignments SET conversation_id = target, pinned_by = cid
        WHERE message_id = ANY(COALESCE(moving, '{}'));
        UPDATE analysis.assignments SET pinned_by = cid
        WHERE message_id = ANY(named) AND conversation_id = target AND (pinned_by IS NULL OR pinned_by < cid);
        IF moving IS NULL THEN
            RETURN 'noop';
        END IF;
        FOREACH s IN ARRAY sources LOOP
            PERFORM analysis.retire_if_empty(s, target, 'merge', cid);
        END LOOP;
        PERFORM analysis.touch_conversation(target);

    ELSIF c.op IN ('relate', 'unrelate') THEN
        ca := analysis.conversation_of((c.args ->> 'a')::bigint);
        cb := analysis.conversation_of((c.args ->> 'b')::bigint);
        DELETE FROM analysis.relations WHERE correction_id = cid;   -- re-resolved from the messages every time
        IF ca IS NULL OR cb IS NULL OR ca = cb THEN
            RETURN 'noop';
        END IF;
        DELETE FROM analysis.relations
        WHERE ((a_id = ca AND b_id = cb) OR (a_id = cb AND b_id = ca))
          AND (origin = 'run' OR correction_id < cid);
        IF c.op = 'relate' THEN
            -- a is the earlier-starting conversation, as in run relations
            IF (SELECT min(message_id) FROM analysis.assignments WHERE conversation_id = cb)
               < (SELECT min(message_id) FROM analysis.assignments WHERE conversation_id = ca) THEN
                SELECT cb, ca INTO ca, cb;
            END IF;
            INSERT INTO analysis.relations (a_id, b_id, kind, evidence, origin, correction_id)
            VALUES (ca, cb, c.args ->> 'kind', jsonb_build_object('a', c.args -> 'a', 'b', c.args -> 'b'),
                    'correction', cid);
        END IF;

    ELSIF c.op = 'keep' THEN
        ca := analysis.conversation_of((c.args ->> 'member')::bigint);
        IF ca IS NULL OR EXISTS (SELECT 1 FROM analysis.conversations WHERE id = ca AND coherent_by >= cid) THEN
            RETURN 'noop';
        END IF;
        UPDATE analysis.conversations
        SET coherent_by = cid, coherent_size = (SELECT count(*) FROM analysis.assignments WHERE conversation_id = ca)
        WHERE id = ca;
    END IF;
    RETURN 'applied';
END $$;

-- After every run: messages a run assigned to a conversation that a correction retired meanwhile follow it to its
-- successor, every accepted correction is reapplied (most are no-ops: pins hold), and proposals whose messages are
-- all gone become obsolete. Returns counts by outcome.
CREATE FUNCTION analysis.reapply_corrections() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    r record;
    res text;
    out jsonb := '{}';
BEGIN
    UPDATE analysis.assignments a SET conversation_id = l.conversation_id
    FROM analysis.lineage l JOIN analysis.conversations o ON o.id = l.predecessor_id
    WHERE a.conversation_id = l.predecessor_id AND o.status = 'retired' AND l.kind = 'merge'
      AND l.correction_id IS NOT NULL;
    FOR r IN SELECT id FROM analysis.corrections WHERE status = 'accepted' ORDER BY id LOOP
        BEGIN
            res := analysis.apply_correction(r.id);
        EXCEPTION WHEN check_violation THEN
            res := 'invalid';
        END;
        out := jsonb_set(out, ARRAY[res], to_jsonb(COALESCE((out ->> res)::int, 0) + 1));
    END LOOP;
    UPDATE analysis.corrections c SET status = 'obsolete'
    WHERE c.status = 'proposed'
      AND NOT EXISTS (SELECT 1 FROM public.v_messages WHERE id = ANY(analysis.correction_ids(c.args)));
    RETURN out;
END $$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA analysis FROM PUBLIC;
