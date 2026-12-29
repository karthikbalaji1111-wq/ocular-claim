ALTER TABLE jobs ADD COLUMN outbound_payload jsonb;
ALTER TABLE jobs ADD CONSTRAINT outbound_payload_delivery_only
    CHECK (kind = 'delivery' OR outbound_payload IS NULL);

CREATE TABLE job_attempts (
    lease_token uuid PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    attempt_no integer NOT NULL CHECK (attempt_no >= 1),
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    outcome text CHECK (outcome IN ('succeeded', 'retry', 'failed', 'expired', 'superseded')),
    duration_seconds double precision CHECK (duration_seconds >= 0),
    error_code text,
    CHECK ((finished_at IS NULL) = (outcome IS NULL))
);
CREATE INDEX job_attempts_job ON job_attempts (job_id, started_at DESC);
CREATE INDEX job_attempts_recent ON job_attempts (finished_at) WHERE finished_at IS NOT NULL;
ALTER TABLE jobs ADD COLUMN manual_takeover_at timestamptz;
ALTER TABLE jobs ADD CONSTRAINT analysis_takeover_only
    CHECK (manual_takeover_at IS NULL OR (kind = 'analysis' AND status = 'failed'));
CREATE INDEX jobs_running_lease ON jobs (kind, lease_until) WHERE status = 'running';
ALTER TABLE photos ADD COLUMN object_version text;
ALTER TABLE photos ADD CONSTRAINT versioned_photo_has_digest CHECK (object_version IS NULL OR normalized_digest IS NOT NULL);
