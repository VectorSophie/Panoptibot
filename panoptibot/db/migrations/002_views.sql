CREATE VIEW v_members WITH (security_barrier = true) AS
SELECT id, display_name, joined_at, left_at
FROM members
WHERE opted_out_at IS NULL AND NOT is_bot;

CREATE VIEW v_messages WITH (security_barrier = true) AS
SELECT m.id, m.channel_id, m.author_id, m.created_at, m.edited_at, m.reply_to_id,
       m.mention_ids, m.attachment_meta, m.sticker_ids, m.content, m.raw
FROM messages m
JOIN channels c ON c.id = m.channel_id
JOIN v_members u ON u.id = m.author_id
WHERE c.in_scope AND m.content_state = 'stored' AND m.deleted_at IS NULL;

CREATE VIEW v_reactions WITH (security_barrier = true) AS
SELECT r.message_id, r.user_id, r.emoji, r.reacted_at, r.source
FROM reactions r
JOIN v_messages m ON m.id = r.message_id
JOIN v_members u ON u.id = r.user_id
WHERE r.removed_at IS NULL;
