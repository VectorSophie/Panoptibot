-- Spec 2 analysis store: revisable analytical state derived from the v_* views. No table holds message text.
-- Privacy: analysis.forget runs in the same transaction as any change that takes a message out of v_messages
-- (triggers on public.messages), and insert guards keep a message deleted mid-run from being written at all.
CREATE SCHEMA analysis;

CREATE TABLE analysis.runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text NOT NULL CHECK (kind IN ('nightly', 'backfill', 'rebuild', 'audit')),
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    code_version text NOT NULL,
    config       jsonb NOT NULL DEFAULT '{}',
    counts       jsonb NOT NULL DEFAULT '{}',
    resources    jsonb NOT NULL DEFAULT '{}',
    error        text
);

CREATE TABLE analysis.containers (
    container_id      bigint PRIMARY KEY,
    assigned_through  bigint,
    backfill_complete boolean NOT NULL DEFAULT false,
    last_run_id       bigint REFERENCES analysis.runs (id),
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE analysis.conversations (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    container_id    bigint NOT NULL,
    status          text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
    title           text,
    description     text,
    text_source_ids bigint[] NOT NULL DEFAULT '{}',
    text_stale      boolean NOT NULL DEFAULT false,
    coherent_by     bigint,
    audited_at      timestamptz,
    run_id          bigint REFERENCES analysis.runs (id),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT text_has_sources
        CHECK ((title IS NULL AND description IS NULL) OR cardinality(text_source_ids) > 0)
);
CREATE INDEX conversations_container ON analysis.conversations (container_id);
CREATE INDEX conversations_text_sources ON analysis.conversations USING gin (text_source_ids);

CREATE TABLE analysis.audits (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id bigint NOT NULL REFERENCES analysis.conversations (id) ON DELETE CASCADE,
    run_id          bigint NOT NULL REFERENCES analysis.runs (id),
    model           text NOT NULL,
    verdict         text NOT NULL CHECK (verdict IN ('coherent', 'over_merged', 'unclear')),
    split_points    bigint[] NOT NULL DEFAULT '{}',
    reason          text CHECK (char_length(reason) <= 160),
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audits_conversation ON analysis.audits (conversation_id);

CREATE TABLE analysis.corrections (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    op         text NOT NULL CHECK (op IN ('merge', 'split', 'move', 'relate', 'unrelate', 'keep')),
    args       jsonb NOT NULL,
    -- the GPU-host role may insert only op, args and audit_id, so its rows are always proposals from an audit
    status     text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'accepted', 'rejected', 'obsolete')),
    origin     text NOT NULL DEFAULT 'audit' CHECK (origin IN ('admin', 'audit')),
    audit_id   bigint REFERENCES analysis.audits (id) ON DELETE SET NULL,
    author_id  bigint,
    created_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz,
    decided_by bigint
);
ALTER TABLE analysis.conversations
    ADD FOREIGN KEY (coherent_by) REFERENCES analysis.corrections (id) ON DELETE SET NULL;

CREATE TABLE analysis.assignments (
    message_id      bigint PRIMARY KEY,
    conversation_id bigint NOT NULL REFERENCES analysis.conversations (id),
    decision        text NOT NULL CHECK (decision IN ('join', 'new', 'ambient')),
    evidence        jsonb NOT NULL DEFAULT '{}',
    flags           text[] NOT NULL DEFAULT '{}',
    uncertain       boolean GENERATED ALWAYS AS (cardinality(flags) > 0) STORED,
    reason          text CHECK (char_length(reason) <= 160),
    pinned_by       bigint REFERENCES analysis.corrections (id),
    stale           boolean NOT NULL DEFAULT false,
    run_id          bigint REFERENCES analysis.runs (id),
    assigned_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX assignments_conversation ON analysis.assignments (conversation_id);

CREATE TABLE analysis.lineage (
    conversation_id bigint NOT NULL REFERENCES analysis.conversations (id),
    predecessor_id  bigint NOT NULL REFERENCES analysis.conversations (id),
    kind            text NOT NULL CHECK (kind IN ('split', 'merge', 'rebuild')),
    run_id          bigint REFERENCES analysis.runs (id),
    correction_id   bigint REFERENCES analysis.corrections (id),
    at              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (conversation_id, predecessor_id),
    CHECK (num_nonnulls(run_id, correction_id) = 1)
);

CREATE TABLE analysis.subtopics (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id bigint NOT NULL REFERENCES analysis.conversations (id) ON DELETE CASCADE,
    level           smallint NOT NULL,
    parent_id       bigint REFERENCES analysis.subtopics (id) ON DELETE CASCADE,
    title           text,
    text_source_ids bigint[] NOT NULL DEFAULT '{}',
    text_stale      boolean NOT NULL DEFAULT false,
    run_id          bigint REFERENCES analysis.runs (id),
    CHECK (title IS NULL OR cardinality(text_source_ids) > 0)
);
CREATE INDEX subtopics_conversation ON analysis.subtopics (conversation_id);
CREATE INDEX subtopics_text_sources ON analysis.subtopics USING gin (text_source_ids);

CREATE TABLE analysis.subtopic_members (
    subtopic_id bigint NOT NULL REFERENCES analysis.subtopics (id) ON DELETE CASCADE,
    message_id  bigint NOT NULL,
    PRIMARY KEY (subtopic_id, message_id)
);
CREATE INDEX subtopic_members_message ON analysis.subtopic_members (message_id);

CREATE TABLE analysis.relations (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    a_id          bigint NOT NULL REFERENCES analysis.conversations (id) ON DELETE CASCADE,
    b_id          bigint NOT NULL REFERENCES analysis.conversations (id) ON DELETE CASCADE,
    kind          text NOT NULL CHECK (kind IN ('continues', 'related_topic')),
    score         real,
    evidence      jsonb NOT NULL DEFAULT '{}',
    origin        text NOT NULL CHECK (origin IN ('run', 'correction')),
    run_id        bigint REFERENCES analysis.runs (id),
    correction_id bigint REFERENCES analysis.corrections (id),
    CHECK (a_id <> b_id)
);

CREATE TABLE analysis.vector_purge (
    point_id  bigint PRIMARY KEY,
    queued_at timestamptz NOT NULL DEFAULT now()
);

-- Explicit replies are observations: never copied, joined live to the current assignments.
CREATE VIEW analysis.reply_links WITH (security_barrier = true) AS
SELECT m.id AS message_id, m.reply_to_id AS parent_id,
       a.conversation_id, p.conversation_id AS parent_conversation_id
FROM public.v_messages m
JOIN analysis.assignments a ON a.message_id = m.id
JOIN analysis.assignments p ON p.message_id = m.reply_to_id;

-- A thread started from a message has that message's id as its channel id.
CREATE VIEW analysis.thread_starts WITH (security_barrier = true) AS
SELECT s.id AS container_id, s.id AS starter_id, s.channel_id AS starter_container_id,
       sa.conversation_id AS starter_conversation_id
FROM public.v_messages s
LEFT JOIN analysis.assignments sa ON sa.message_id = s.id
WHERE EXISTS (SELECT 1 FROM public.v_messages t WHERE t.channel_id = s.id);

-- Lock the source messages (in id order, the order every writer uses) and return those still visible. A deletion
-- either committed before (not returned) or waits for the caller's commit and then forgets what it wrote.
CREATE FUNCTION analysis.lock_sources(ids bigint[]) RETURNS bigint[]
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    PERFORM 1 FROM public.messages WHERE id = ANY(ids) ORDER BY id FOR SHARE;
    RETURN ARRAY(SELECT id FROM public.v_messages WHERE id = ANY(ids) ORDER BY id);
END $$;

CREATE FUNCTION analysis.guard_message() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    IF cardinality(analysis.lock_sources(ARRAY[NEW.message_id])) = 1 THEN
        RETURN NEW;
    END IF;
    RETURN NULL;  -- the message left v_messages: skip the row
END $$;

CREATE TRIGGER guard BEFORE INSERT OR UPDATE OF message_id ON analysis.assignments
    FOR EACH ROW EXECUTE FUNCTION analysis.guard_message();
CREATE TRIGGER guard BEFORE INSERT OR UPDATE OF message_id ON analysis.subtopic_members
    FOR EACH ROW EXECUTE FUNCTION analysis.guard_message();

CREATE FUNCTION analysis.guard_text() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    row_json jsonb := to_jsonb(NEW);
BEGIN
    IF row_json ->> 'title' IS NULL AND row_json ->> 'description' IS NULL THEN
        RETURN NEW;
    END IF;
    IF cardinality(analysis.lock_sources(NEW.text_source_ids))
       = (SELECT count(DISTINCT x) FROM unnest(NEW.text_source_ids) x) THEN
        RETURN NEW;
    END IF;
    -- a source message left v_messages: keep the row, drop the text it would have carried
    RETURN jsonb_populate_record(NEW, '{"title": null, "description": null, "text_stale": true}');
END $$;

CREATE TRIGGER guard_text BEFORE INSERT OR UPDATE OF title, description, text_source_ids ON analysis.conversations
    FOR EACH ROW EXECUTE FUNCTION analysis.guard_text();
CREATE TRIGGER guard_text BEFORE INSERT OR UPDATE OF title, text_source_ids ON analysis.subtopics
    FOR EACH ROW EXECUTE FUNCTION analysis.guard_text();

-- Remove (or, for edits, invalidate) everything derived from these messages. Generated text and reasons in their
-- conversations are nulled because they may restate any message the model saw. Message ids that remain elsewhere
-- (evidence, split points, lineage, corrections) are metadata, like the tombstone row in public.messages.
CREATE FUNCTION analysis.forget(ids bigint[], keep_membership boolean) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
    convs bigint[];
BEGIN
    IF cardinality(ids) = 0 THEN
        RETURN;
    END IF;
    convs := ARRAY(
        SELECT conversation_id FROM analysis.assignments WHERE message_id = ANY(ids)
        UNION SELECT id FROM analysis.conversations WHERE text_source_ids && ids
        UNION SELECT conversation_id FROM analysis.subtopics WHERE text_source_ids && ids);
    UPDATE analysis.conversations SET title = NULL, description = NULL, text_stale = true WHERE id = ANY(convs);
    UPDATE analysis.subtopics SET title = NULL, text_stale = true WHERE conversation_id = ANY(convs);
    UPDATE analysis.assignments SET reason = NULL WHERE conversation_id = ANY(convs) AND reason IS NOT NULL;
    UPDATE analysis.audits SET reason = NULL WHERE conversation_id = ANY(convs) AND reason IS NOT NULL;
    IF keep_membership THEN
        UPDATE analysis.assignments SET stale = true WHERE message_id = ANY(ids);
    ELSE
        DELETE FROM analysis.subtopic_members WHERE message_id = ANY(ids);
        DELETE FROM analysis.assignments WHERE message_id = ANY(ids);
    END IF;
    INSERT INTO analysis.vector_purge (point_id) SELECT DISTINCT unnest(ids) ON CONFLICT DO NOTHING;
END $$;

-- Every path that takes a message out of v_messages changes its row: deletion and withholding (opt-out) leave
-- 'stored'; a channel leaving scope deletes its rows. An edit changes stored content.
CREATE FUNCTION analysis.on_messages_update() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    PERFORM analysis.forget(ARRAY(
        SELECT o.id FROM old_rows o JOIN new_rows n ON n.id = o.id
        WHERE o.content_state = 'stored' AND n.content_state <> 'stored'), false);
    PERFORM analysis.forget(ARRAY(
        SELECT o.id FROM old_rows o JOIN new_rows n ON n.id = o.id
        WHERE o.content_state = 'stored' AND n.content_state = 'stored' AND n.content IS DISTINCT FROM o.content), true);
    RETURN NULL;
END $$;

CREATE FUNCTION analysis.on_messages_delete() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    PERFORM analysis.forget(ARRAY(SELECT id FROM old_rows WHERE content_state = 'stored'), false);
    RETURN NULL;
END $$;

CREATE TRIGGER analysis_forget_update AFTER UPDATE ON public.messages
    REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
    FOR EACH STATEMENT EXECUTE FUNCTION analysis.on_messages_update();
CREATE TRIGGER analysis_forget_delete AFTER DELETE ON public.messages
    REFERENCING OLD TABLE AS old_rows
    FOR EACH STATEMENT EXECUTE FUNCTION analysis.on_messages_delete();

-- A run that finishes ok beats the 'analysis' heartbeat, so the GPU-host role never needs access to heartbeat.
CREATE FUNCTION analysis.beat_on_run() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    INSERT INTO public.heartbeat (service, beat_at, details)
    VALUES ('analysis', now(), jsonb_build_object('run_id', NEW.id, 'kind', NEW.kind, 'counts', NEW.counts))
    ON CONFLICT (service) DO UPDATE SET beat_at = EXCLUDED.beat_at, details = EXCLUDED.details;
    RETURN NULL;
END $$;

CREATE TRIGGER beat AFTER UPDATE OF status ON analysis.runs
    FOR EACH ROW WHEN (NEW.status = 'ok' AND OLD.status <> 'ok')
    EXECUTE FUNCTION analysis.beat_on_run();

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA analysis FROM PUBLIC;
