BEGIN;
SET LOCAL search_path = public, extensions;

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS workspaces (
    id uuid PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id uuid NOT NULL REFERENCES workspaces ON DELETE CASCADE,
    user_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN ('owner', 'admin', 'editor', 'viewer')),
    PRIMARY KEY (workspace_id, user_id)
);

CREATE TABLE IF NOT EXISTS documents (
    id uuid PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES workspaces ON DELETE CASCADE,
    filename text NOT NULL,
    latest_version integer NOT NULL DEFAULT 0,
    active_version integer,
    UNIQUE (workspace_id, filename)
);

CREATE TABLE IF NOT EXISTS document_versions (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
    version integer NOT NULL,
    storage_key text NOT NULL,
    sha256 text NOT NULL,
    size_bytes integer NOT NULL,
    chunking_version text NOT NULL,
    embedding_model text NOT NULL,
    embedding_dimension integer NOT NULL CHECK (embedding_dimension BETWEEN 1 AND 16000),
    state text NOT NULL DEFAULT 'PENDING',
    chunk_count integer,
    UNIQUE (document_id, version)
);

CREATE TABLE IF NOT EXISTS ingestion_jobs (
    id uuid PRIMARY KEY,
    version_id uuid UNIQUE NOT NULL REFERENCES document_versions ON DELETE CASCADE,
    state text NOT NULL DEFAULT 'PENDING',
    attempts integer NOT NULL DEFAULT 0,
    lease_token uuid,
    lease_until timestamptz,
    next_ordinal integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    duration_ms bigint,
    error text
);

CREATE TABLE IF NOT EXISTS outbox_events (
    job_id uuid PRIMARY KEY REFERENCES ingestion_jobs ON DELETE CASCADE,
    event_type text NOT NULL DEFAULT 'index_document',
    available_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz
);

CREATE INDEX IF NOT EXISTS outbox_unpublished ON outbox_events (available_at) WHERE published_at IS NULL;
CREATE INDEX IF NOT EXISTS ingestion_job_recovery ON ingestion_jobs (state, lease_until);

CREATE TABLE IF NOT EXISTS document_chunks (
    version_id uuid NOT NULL REFERENCES document_versions ON DELETE CASCADE,
    ordinal integer NOT NULL,
    page_number integer,
    text text NOT NULL,
    embedding vector NOT NULL,
    search_vector tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED,
    PRIMARY KEY (version_id, ordinal)
);

CREATE OR REPLACE VIEW active_document_chunks AS
SELECT d.workspace_id, d.id AS document_id, c.*, v.embedding_model, v.embedding_dimension
FROM documents d
JOIN document_versions v ON v.document_id = d.id AND v.version = d.active_version
JOIN document_chunks c ON c.version_id = v.id
WHERE v.state = 'READY';

-- These tables are accessed through the backend's direct database connection.
REVOKE ALL ON workspaces, workspace_members, documents, document_versions,
    ingestion_jobs, outbox_events, document_chunks, active_document_chunks FROM PUBLIC;
DO $$
DECLARE
    api_role text;
BEGIN
    FOR api_role IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')
    LOOP
        EXECUTE format(
            'REVOKE ALL ON workspaces, workspace_members, documents, document_versions, ingestion_jobs, outbox_events, document_chunks, active_document_chunks FROM %I',
            api_role
        );
    END LOOP;
END $$;

COMMIT;
