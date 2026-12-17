-- Spec 2, section 6.4 (revised 2026-12-17): shared participants and closeness in time nominate candidates; a judge
-- types a relation only with cited evidence on both sides. `similar` keeps similarity without an established
-- relationship. Run relations from the old rule are dropped and recomputed by the next run.
ALTER TABLE analysis.relations DROP CONSTRAINT relations_kind_check;
DELETE FROM analysis.relations WHERE origin = 'run';
ALTER TABLE analysis.relations ADD CONSTRAINT relations_kind_check
    CHECK (kind IN ('candidate', 'continues', 'references', 'recurring_topic', 'similar'));
-- corrections relate with a typed kind only
ALTER TABLE analysis.relations ADD CONSTRAINT relations_correction_typed
    CHECK (origin = 'run' OR kind IN ('continues', 'references', 'recurring_topic'));
CREATE INDEX relations_a ON analysis.relations (a_id);
CREATE INDEX relations_b ON analysis.relations (b_id);
-- recompute candidates for every active conversation on the next run
UPDATE analysis.conversations SET text_stale = true WHERE status = 'active';
