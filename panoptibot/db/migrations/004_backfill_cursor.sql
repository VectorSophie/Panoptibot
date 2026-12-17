-- Spec 2, section 6.7: backfill phase B (older history) has its own cursor below the seam where phase A started.
ALTER TABLE analysis.containers
    ADD COLUMN seam_id bigint NOT NULL DEFAULT 0,          -- phase A assigns after this id, phase B up to it
    ADD COLUMN backfill_through bigint NOT NULL DEFAULT 0,  -- phase B cursor
    ADD COLUMN started_at timestamptz NOT NULL DEFAULT now();
