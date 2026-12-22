-- Schema for the Document Intelligence & Research Assistant.
-- {dim} is replaced with EMBEDDING_DIM at start-up.

CREATE EXTENSION IF NOT EXISTS vector;

-- ------------------------------------------------------------------ users and workspaces
CREATE TABLE IF NOT EXISTS users (
    id             uuid PRIMARY KEY,
    email          text NOT NULL UNIQUE,
    name           text NOT NULL,
    password_hash  text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS workspaces (
    id          uuid PRIMARY KEY,
    name        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- A user's role inside one workspace: owner > editor > viewer.
CREATE TABLE IF NOT EXISTS memberships (
    user_id       uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    role          text NOT NULL CHECK (role IN ('owner', 'editor', 'viewer')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, workspace_id)
);

CREATE TABLE IF NOT EXISTS documents (
    id                uuid PRIMARY KEY,
    filename          text NOT NULL,
    file_type         text NOT NULL,              -- pdf | docx
    file_hash         text NOT NULL UNIQUE,       -- sha256, prevents duplicate uploads
    title             text,
    doc_role          text,                       -- proposal | project_update | risk_register | other
    status            text,                       -- draft | proposed | approved | superseded | unknown
    version_label     text,
    document_date     date,
    project_name      text,
    summary           text,
    page_count        int,
    ocr_pages         int[] NOT NULL DEFAULT '{}',
    extraction_method text,                       -- native | ocr | mixed
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS chunks (
    id           bigserial PRIMARY KEY,
    document_id  uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index  int NOT NULL,
    page_start   int,
    page_end     int,
    section      text,
    content      text NOT NULL,
    embedding    vector({dim}) NOT NULL,
    fts          tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED
);

CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw
    ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_fts_gin ON chunks USING gin (fts);
CREATE INDEX IF NOT EXISTS chunks_document_id ON chunks (document_id);

-- Key facts extracted at ingestion time (budget, completion date, manager, ...).
CREATE TABLE IF NOT EXISTS facts (
    id           bigserial PRIMARY KEY,
    document_id  uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    field        text NOT NULL,
    value        text NOT NULL,
    quote        text,
    page         int,
    section      text
);
CREATE INDEX IF NOT EXISTS facts_document_id ON facts (document_id);

CREATE TABLE IF NOT EXISTS reports (
    id          uuid PRIMARY KEY,
    title       text NOT NULL,
    request     text,
    content     jsonb NOT NULL,
    sources     jsonb NOT NULL DEFAULT '[]',
    version     int NOT NULL DEFAULT 1,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS report_messages (
    id          bigserial PRIMARY KEY,
    report_id   uuid NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    role        text NOT NULL,                     -- user | assistant
    content     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- ------------------------------------------------------------------ workspace isolation
-- Every row of document data belongs to exactly one workspace. Queries always filter on it.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS workspace_id uuid REFERENCES workspaces(id) ON DELETE CASCADE;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS uploaded_by uuid REFERENCES users(id) ON DELETE SET NULL;
ALTER TABLE chunks    ADD COLUMN IF NOT EXISTS workspace_id uuid REFERENCES workspaces(id) ON DELETE CASCADE;
ALTER TABLE facts     ADD COLUMN IF NOT EXISTS workspace_id uuid REFERENCES workspaces(id) ON DELETE CASCADE;
ALTER TABLE reports   ADD COLUMN IF NOT EXISTS workspace_id uuid REFERENCES workspaces(id) ON DELETE CASCADE;
ALTER TABLE reports   ADD COLUMN IF NOT EXISTS created_by uuid REFERENCES users(id) ON DELETE SET NULL;

-- Data created before workspaces existed has no owner and is removed.
DELETE FROM documents WHERE workspace_id IS NULL;
DELETE FROM reports WHERE workspace_id IS NULL;

-- The same file may be uploaded to different workspaces, but only once per workspace.
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_file_hash_key;
CREATE UNIQUE INDEX IF NOT EXISTS documents_workspace_hash ON documents (workspace_id, file_hash);
CREATE INDEX IF NOT EXISTS chunks_workspace_id ON chunks (workspace_id);
CREATE INDEX IF NOT EXISTS facts_workspace_id ON facts (workspace_id);
CREATE INDEX IF NOT EXISTS reports_workspace_id ON reports (workspace_id);

-- ---------------------------------------------------------------------------
-- Background jobs: uploads and reports run here so the API answers at once and
-- work survives a crash or restart. The uploaded file is kept in `input` until the
-- job succeeds, so a failed or interrupted job can be retried.
CREATE TABLE IF NOT EXISTS jobs (
    id                uuid PRIMARY KEY,
    workspace_id      uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    created_by        uuid REFERENCES users(id) ON DELETE SET NULL,
    kind              text NOT NULL CHECK (kind IN ('ingest', 'report', 'report_edit', 'analyze', 'reindex', 'research')),
    label             text NOT NULL,
    status            text NOT NULL DEFAULT 'queued'
                      CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    progress          integer NOT NULL DEFAULT 0,
    stage             text,
    payload           jsonb NOT NULL DEFAULT '{}'::jsonb,
    input             bytea,
    result            jsonb,
    error             text,
    attempts          integer NOT NULL DEFAULT 0,
    max_attempts      integer NOT NULL DEFAULT 3,
    cancel_requested  boolean NOT NULL DEFAULT false,
    run_after         timestamptz NOT NULL DEFAULT now(),
    worker            text,
    heartbeat_at      timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now(),
    started_at        timestamptz,
    finished_at       timestamptz
);
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs (status, run_after);
CREATE INDEX IF NOT EXISTS jobs_workspace ON jobs (workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS job_events (
    id          bigserial PRIMARY KEY,
    job_id      uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    level       text NOT NULL DEFAULT 'info' CHECK (level IN ('info', 'warning', 'error')),
    message     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events (job_id, id);

-- ---------------------------------------------------------------------------
-- Spreadsheets and CSV: cell ranges for citations, parsed cells for calculations.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS cell_range text;
ALTER TABLE facts ADD COLUMN IF NOT EXISTS cell_range text;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS structured jsonb;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS data_summary text;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS quality_notes jsonb NOT NULL DEFAULT '[]'::jsonb;

-- ---------------------------------------------------------------------------
-- Document relationships and workspace analysis (conflicts, information gaps).
ALTER TABLE documents ADD COLUMN IF NOT EXISTS doc_references jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS open_items jsonb NOT NULL DEFAULT '[]'::jsonb;

CREATE TABLE IF NOT EXISTS document_relations (
    id            uuid PRIMARY KEY,
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source_id     uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    target_id     uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    relation      text NOT NULL CHECK (relation IN ('supersedes', 'amends', 'responds_to', 'references')),
    quote         text NOT NULL,
    explanation   text,
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS document_relations_workspace ON document_relations (workspace_id);

CREATE TABLE IF NOT EXISTS workspace_analysis (
    workspace_id    uuid PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
    conflicts       jsonb NOT NULL DEFAULT '[]'::jsonb,
    gaps            jsonb NOT NULL DEFAULT '[]'::jsonb,
    document_count  integer NOT NULL DEFAULT 0,
    updated_at      timestamptz NOT NULL DEFAULT now()
);


-- ---------------------------------------------------------------------------
-- Original files (needed to reindex, replace and download) and manual version links.
CREATE TABLE IF NOT EXISTS document_files (
    document_id  uuid PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    data         bytea NOT NULL,
    size         integer NOT NULL
);
ALTER TABLE documents ADD COLUMN IF NOT EXISTS indexed_at timestamptz;
-- 'analysis' links are rebuilt on every analysis run; 'user' links (a replacement upload) are kept.
ALTER TABLE document_relations ADD COLUMN IF NOT EXISTS origin text NOT NULL DEFAULT 'analysis';

-- ---------------------------------------------------------------------------
-- Conversations: follow-up questions are answered in the context of earlier turns.
CREATE TABLE IF NOT EXISTS conversations (
    id            uuid PRIMARY KEY,
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id       uuid REFERENCES users(id) ON DELETE CASCADE,
    title         text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversations_user ON conversations (workspace_id, user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS conversation_turns (
    id                   bigserial PRIMARY KEY,
    conversation_id      uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    question             text NOT NULL,
    standalone_question  text,
    answer               jsonb NOT NULL,
    created_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversation_turns_conversation ON conversation_turns (conversation_id, id);

-- ---------------------------------------------------------------------------
-- External research: kept apart from the (fictional) project documents.
CREATE TABLE IF NOT EXISTS research_runs (
    id            uuid PRIMARY KEY,
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    created_by    uuid REFERENCES users(id) ON DELETE SET NULL,
    status        text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'succeeded', 'failed', 'cancelled')),
    plan          jsonb NOT NULL DEFAULT '{}'::jsonb,
    findings      jsonb NOT NULL DEFAULT '{}'::jsonb,
    log           jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz
);
CREATE INDEX IF NOT EXISTS research_runs_workspace ON research_runs (workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS external_sources (
    id            uuid PRIMARY KEY,
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    run_id        uuid REFERENCES research_runs(id) ON DELETE CASCADE,  -- NULL: added by a user, kept across runs
    provider      text NOT NULL,                                        -- ABS | web
    title         text NOT NULL,
    url           text NOT NULL,
    content       text NOT NULL,
    data          jsonb NOT NULL DEFAULT '{}'::jsonb,
    added_by      uuid REFERENCES users(id) ON DELETE SET NULL,
    retrieved_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS external_sources_workspace ON external_sources (workspace_id, run_id);

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check CHECK (kind IN ('ingest', 'report', 'report_edit', 'analyze', 'reindex', 'research'));

-- ------------------------------------------------------------------ report versions
-- Every version of a report is kept: generation, each edit (with the sections it changed) and
-- restores. reports.content is the latest version.
CREATE TABLE IF NOT EXISTS report_versions (
    report_id         uuid NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    version           int NOT NULL,
    title             text NOT NULL,
    content           jsonb NOT NULL,
    sources           jsonb NOT NULL DEFAULT '[]',
    instruction       text,
    changed_sections  text[] NOT NULL DEFAULT '{}',
    created_by        uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (report_id, version)
);
