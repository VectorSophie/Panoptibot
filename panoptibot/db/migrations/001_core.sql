CREATE TABLE channels (
    id          bigint PRIMARY KEY,
    name        text NOT NULL,
    kind        text NOT NULL,
    parent_id   bigint,
    category_id bigint,
    in_scope    boolean NOT NULL DEFAULT false,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE members (
    id           bigint PRIMARY KEY,
    display_name text NOT NULL,
    is_bot       boolean NOT NULL DEFAULT false,
    joined_at    timestamptz,
    left_at      timestamptz,
    opted_out_at timestamptz,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (
    id              bigint PRIMARY KEY,
    channel_id      bigint NOT NULL,
    author_id       bigint NOT NULL,
    created_at      timestamptz NOT NULL,
    edited_at       timestamptz,
    deleted_at      timestamptz,
    reply_to_id     bigint,
    mention_ids     bigint[] NOT NULL DEFAULT '{}',
    attachment_meta jsonb NOT NULL DEFAULT '[]',
    sticker_ids     bigint[] NOT NULL DEFAULT '{}',
    content         text,
    content_state   text NOT NULL CHECK (content_state IN ('pending', 'stored', 'withheld', 'deleted')),
    raw             jsonb,
    source          text NOT NULL CHECK (source IN ('live', 'backfill')),
    ingested_at     timestamptz NOT NULL DEFAULT now(),
    verified_at     timestamptz,
    CONSTRAINT content_only_when_stored
        CHECK (content_state = 'stored' OR (content IS NULL AND raw IS NULL))
);
CREATE INDEX messages_channel_created ON messages (channel_id, created_at);
CREATE INDEX messages_author ON messages (author_id);

CREATE TABLE reactions (
    message_id bigint NOT NULL,
    user_id    bigint NOT NULL,
    emoji      text NOT NULL,
    reacted_at timestamptz,
    removed_at timestamptz,
    source     text NOT NULL CHECK (source IN ('live', 'backfill')),
    PRIMARY KEY (message_id, user_id, emoji)
);

CREATE TABLE ingest_cursors (
    channel_id         bigint PRIMARY KEY,
    newest_seen_id     bigint,
    oldest_seen_id     bigint,
    backfill_complete  boolean NOT NULL DEFAULT false,
    last_reconciled_at timestamptz,
    last_verified_at   timestamptz
);

CREATE TABLE heartbeat (
    service text PRIMARY KEY,
    beat_at timestamptz NOT NULL,
    details jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE scope_state (
    version            integer PRIMARY KEY,
    notice_posted_at   timestamptz,
    content_enabled_at timestamptz
);
