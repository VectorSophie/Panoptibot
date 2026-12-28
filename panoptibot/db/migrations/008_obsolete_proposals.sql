-- Historical expansion, stage 0: a rebuild (a seam between stages, or a targeted rebuild) that changes a
-- conversation makes the audit proposals about it obsolete, since they describe a conversation that no longer
-- exists in that form. The GPU-host role may not update corrections, so this is its only way to do so; the
-- previous status and the reason are kept in args.
CREATE FUNCTION analysis.obsolete_proposals(convs bigint[]) RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    WITH u AS (
        UPDATE analysis.corrections p SET status = 'obsolete', decided_at = now(),
               args = p.args || jsonb_build_object('obsoleted', jsonb_build_object(
                   'previous_status', 'proposed', 'at', now(),
                   'reason', 'a rebuild changed the conversation it was proposed for'))
        FROM analysis.audits a
        WHERE p.audit_id = a.id AND p.status = 'proposed'
          AND (a.conversation_id = ANY(convs) OR a.other_id = ANY(convs))
        RETURNING 1)
    SELECT count(*)::integer FROM u
$$;

REVOKE ALL ON FUNCTION analysis.obsolete_proposals(bigint[]) FROM PUBLIC;
