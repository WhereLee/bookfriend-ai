CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS memory_meta (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS memory_items (
    id UUID PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('episode','fact','reflection','persona','relationship','procedure','prospective','affect','summary')),
    fact_type TEXT NULL CHECK (fact_type IS NULL OR fact_type IN ('preference','habit','opinion','reading_state','event','relationship_observation','context')),
    scope_kind TEXT NOT NULL CHECK (scope_kind IN ('global','book','session')),
    book_id TEXT NULL,
    origin_session_id TEXT NULL,
    subject TEXT NOT NULL CHECK (subject IN ('reader','companion','relationship','conversation')),
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL CHECK (status IN ('candidate','pending','active','confirmed','disputed','superseded','archived','purged')),
    source_type TEXT NOT NULL CHECK (source_type IN ('session_user','session_assistant','user_confirmation','user_dispute','system_rule','imported')),
    epistemic_type TEXT NOT NULL CHECK (epistemic_type IN ('reported','observed','inferred','evaluative','assistant_disclosure')),
    importance REAL NOT NULL DEFAULT 0.5 CHECK (importance >= 0 AND importance <= 1),
    confidence REAL NOT NULL DEFAULT 0.5 CHECK (confidence >= 0 AND confidence <= 1),
    valence REAL NULL CHECK (valence IS NULL OR (valence >= -1 AND valence <= 1)),
    arousal REAL NULL CHECK (arousal IS NULL OR (arousal >= 0 AND arousal <= 1)),
    support_score DOUBLE PRECISION NOT NULL DEFAULT 0,
    challenge_score DOUBLE PRECISION NOT NULL DEFAULT 0,
    evidence_count INTEGER NOT NULL DEFAULT 0,
    event_time TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_accessed_at TIMESTAMPTZ NULL,
    access_count INTEGER NOT NULL DEFAULT 0,
    supersedes_id UUID NULL REFERENCES memory_items(id),
    superseded_by UUID NULL REFERENCES memory_items(id),
    archived_at TIMESTAMPTZ NULL,
    purged_at TIMESTAMPTZ NULL,
    content_hash TEXT NOT NULL,
    search_text TEXT NOT NULL DEFAULT '',
    CHECK (scope_kind <> 'book' OR book_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS memory_items_scope_idx
    ON memory_items (scope_kind, book_id, status, kind);
CREATE INDEX IF NOT EXISTS memory_items_origin_session_idx
    ON memory_items (origin_session_id);
CREATE INDEX IF NOT EXISTS memory_items_event_time_idx
    ON memory_items (event_time DESC);
CREATE INDEX IF NOT EXISTS memory_items_search_trgm_idx
    ON memory_items USING gin (search_text gin_trgm_ops);
CREATE UNIQUE INDEX IF NOT EXISTS memory_items_dedupe_idx
    ON memory_items (scope_kind, COALESCE(book_id, ''), subject, kind, COALESCE(fact_type, ''), content_hash)
    WHERE status NOT IN ('archived', 'superseded', 'purged');

CREATE TABLE IF NOT EXISTS memory_evidence (
    id UUID PRIMARY KEY,
    memory_id UUID NOT NULL REFERENCES memory_items(id),
    stance TEXT NOT NULL CHECK (stance IN ('support','challenge')),
    source_type TEXT NOT NULL CHECK (source_type IN ('session_user','session_assistant','user_confirmation','user_dispute','system_rule','imported')),
    session_id TEXT NULL,
    event_seq INTEGER NULL,
    speaker_role TEXT NULL CHECK (speaker_role IS NULL OR speaker_role IN ('user','assistant','system')),
    excerpt TEXT NULL,
    excerpt_hash TEXT NULL,
    weight REAL NOT NULL DEFAULT 0.5,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    note TEXT NULL
);

CREATE INDEX IF NOT EXISTS memory_evidence_memory_idx
    ON memory_evidence (memory_id, stance, observed_at DESC);
CREATE INDEX IF NOT EXISTS memory_evidence_session_idx
    ON memory_evidence (session_id, event_seq);

CREATE TABLE IF NOT EXISTS memory_links (
    from_id UUID NOT NULL REFERENCES memory_items(id),
    to_id UUID NOT NULL REFERENCES memory_items(id),
    relation TEXT NOT NULL CHECK (relation IN ('derived_from','supersedes','contradicts','related_to','part_of')),
    weight REAL NOT NULL DEFAULT 1.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (from_id, to_id, relation)
);

CREATE TABLE IF NOT EXISTS memory_events (
    seq BIGSERIAL PRIMARY KEY,
    event_id UUID UNIQUE NOT NULL,
    memory_id UUID NULL,
    event_type TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    actor TEXT NOT NULL DEFAULT 'pipeline',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    idempotency_key TEXT UNIQUE NULL
);

CREATE INDEX IF NOT EXISTS memory_events_memory_idx
    ON memory_events (memory_id, seq DESC);

CREATE TABLE IF NOT EXISTS memory_embeddings (
    memory_id UUID NOT NULL REFERENCES memory_items(id),
    model_key TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    embedding vector(768) NOT NULL,
    content_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (memory_id, model_key)
);

CREATE INDEX IF NOT EXISTS memory_embeddings_hnsw_idx
    ON memory_embeddings USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

CREATE TABLE IF NOT EXISTS memory_jobs (
    id UUID PRIMARY KEY,
    job_type TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL CHECK (status IN ('queued','running','done','failed','dead')),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    run_after TIMESTAMPTZ NULL,
    locked_until TIMESTAMPTZ NULL,
    locked_by TEXT NULL,
    last_error TEXT NULL,
    idempotency_key TEXT UNIQUE NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS memory_jobs_claim_idx
    ON memory_jobs (status, run_after, created_at);
CREATE INDEX IF NOT EXISTS memory_jobs_type_idx
    ON memory_jobs (job_type, status);

CREATE TABLE IF NOT EXISTS memory_revisions (
    id UUID PRIMARY KEY,
    memory_id UUID NOT NULL,
    revision INTEGER NOT NULL,
    before JSONB NOT NULL,
    after JSONB NOT NULL,
    actor TEXT NOT NULL DEFAULT 'user',
    reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (memory_id, revision)
);

CREATE TABLE IF NOT EXISTS memory_recall_log (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NULL,
    trigger TEXT NOT NULL DEFAULT 'tool',
    query_hash TEXT NOT NULL,
    scope_summary TEXT NOT NULL DEFAULT '',
    returned_ids UUID[] NOT NULL DEFAULT '{}'::uuid[],
    latency_ms INTEGER NOT NULL DEFAULT 0,
    vector_used BOOLEAN NOT NULL DEFAULT false,
    rerank_used BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO memory_meta (key, value) VALUES
    ('schema_version', '"1"'::jsonb),
    ('embedding_model', '"bge-base-zh-v1.5"'::jsonb),
    ('embedding_dim', '768'::jsonb),
    ('embedding_content_version', '"v1"'::jsonb)
ON CONFLICT (key) DO NOTHING;
