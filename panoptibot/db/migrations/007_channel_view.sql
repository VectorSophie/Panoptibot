-- Channel names for analysis and publications (the Weekly Observer says where something happened). Like the other
-- views it shows only in-scope channels; names are metadata, never message content. Threads keep their parent.
CREATE VIEW v_channels WITH (security_barrier = true) AS
SELECT id, name, kind, parent_id
FROM channels
WHERE in_scope;
