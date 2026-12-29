CREATE TABLE claims (
    id uuid PRIMARY KEY,
    tenant text NOT NULL,
    owner text NOT NULL,
    external_id text NOT NULL,
    item text NOT NULL,
    messages jsonb NOT NULL,
    history_flags jsonb NOT NULL,
    input_digest text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant, external_id)
);
CREATE INDEX claims_owner_queue ON claims (tenant, owner, created_at DESC, id DESC);
CREATE INDEX claims_tenant_queue ON claims (tenant, created_at DESC, id DESC);

CREATE TABLE photos (
    id uuid PRIMARY KEY,
    claim_id uuid NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    upload_id text NOT NULL,
    storage_key text NOT NULL UNIQUE,
    submitted_view text NOT NULL,
    width integer NOT NULL,
    height integer NOT NULL,
    digest text NOT NULL,
    UNIQUE (claim_id, upload_id)
);

CREATE TABLE assessments (
    claim_id uuid PRIMARY KEY REFERENCES claims(id) ON DELETE CASCADE,
    bundle text NOT NULL,
    rules_version text NOT NULL,
    finding jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE dispositions (
    id uuid PRIMARY KEY,
    claim_id uuid NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    revision integer NOT NULL,
    actor text NOT NULL,
    decision text NOT NULL,
    reason text NOT NULL,
    overrides boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (claim_id, revision)
);

CREATE TABLE jobs (
    id uuid PRIMARY KEY,
    claim_id uuid NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('analysis', 'delivery')),
    event_id uuid UNIQUE REFERENCES dispositions(id) ON DELETE CASCADE,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    attempts integer NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    lease_token uuid,
    last_error text,
    elapsed_seconds double precision,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    CHECK ((kind = 'analysis') = (event_id IS NULL))
);
CREATE UNIQUE INDEX one_analysis_per_claim ON jobs (claim_id) WHERE kind = 'analysis';
CREATE INDEX jobs_ready ON jobs (kind, available_at, created_at) WHERE status IN ('queued', 'running');

CREATE TABLE idempotency (
    tenant text NOT NULL,
    principal text NOT NULL,
    operation text NOT NULL,
    request_key text NOT NULL,
    digest text NOT NULL,
    result_id uuid NOT NULL,
    PRIMARY KEY (tenant, principal, operation, request_key)
);

CREATE TABLE audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id uuid NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    actor text NOT NULL,
    action text NOT NULL,
    details jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_claim ON audit (claim_id, id);

CREATE TABLE worker_health (
    id uuid PRIMARY KEY,
    bundle text NOT NULL,
    updated_at timestamptz NOT NULL
);
