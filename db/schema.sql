-- Safe to run many times. run.sh applies it on every start.

-- ============ DATA PLANE ============

-- Raw text exactly as we received it (phone numbers masked). Never edited.
-- Every quote we show is checked against this text.
CREATE TABLE IF NOT EXISTS documents (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_type   TEXT NOT NULL CHECK (source_type IN
                    ('web_search', 'broker_message', 'pasted_listing', 'call_transcript')),
    url           TEXT,
    masked_text   TEXT NOT NULL,
    contact_phone TEXT,
    content_hash  TEXT NOT NULL UNIQUE,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at  TIMESTAMPTZ
);

-- The current best values, so SQL can filter fast. Rebuilt by code from facts.
-- NULL always means "we do not know" (or "sources disagree").
CREATE TABLE IF NOT EXISTS listings (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    city         TEXT,
    locality     TEXT,
    building     TEXT,
    unit         TEXT,
    bhk          NUMERIC(3,1),
    area_sqft    NUMERIC(10,1),
    area_type    TEXT,
    price_inr    BIGINT,
    floor        INT,                -- 0 = ground floor
    available    BOOLEAN,
    broker_phone TEXT,
    merged_into  BIGINT REFERENCES listings(id),   -- set = this is a duplicate; clear it to undo
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS listings_filter ON listings (city, bhk, price_inr) WHERE merged_into IS NULL;
CREATE INDEX IF NOT EXISTS listings_merged ON listings (merged_into);

-- The truth. A fact cannot exist without a document and a quote.
-- Facts that disagree sit side by side; nothing is overwritten.
CREATE TABLE IF NOT EXISTS facts (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    listing_id  BIGINT NOT NULL REFERENCES listings(id),
    document_id BIGINT NOT NULL REFERENCES documents(id),
    field       TEXT NOT NULL,
    value       JSONB NOT NULL,
    quote       TEXT NOT NULL CHECK (quote <> ''),
    seen_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (listing_id, document_id, field, value)
);

CREATE TABLE IF NOT EXISTS merge_log (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kept_id    BIGINT NOT NULL REFERENCES listings(id),
    other_id   BIGINT NOT NULL REFERENCES listings(id),
    decision   TEXT NOT NULL CHECK (decision IN ('merged', 'possible_duplicate', 'unmerged')),
    reasons    JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The event queue. Workers read it with FOR UPDATE SKIP LOCKED.
CREATE TABLE IF NOT EXISTS events (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         TEXT NOT NULL,
    payload      JSONB NOT NULL,
    dedupe_key   TEXT NOT NULL UNIQUE,
    status       TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'working', 'done', 'failed')),
    attempts     INT NOT NULL DEFAULT 0,
    run_after    TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_until TIMESTAMPTZ,
    last_error   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_ready ON events (run_after) WHERE status IN ('queued', 'working');

-- One row per real search. Used as the cache AND to count searches in the last minute.
CREATE TABLE IF NOT EXISTS searches (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    query_key    TEXT NOT NULL,
    results      JSONB,               -- NULL = the search failed or is still running
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS searches_key ON searches (query_key, requested_at DESC);

-- ============ QUERY PLANE ============

CREATE TABLE IF NOT EXISTS requests (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id    TEXT NOT NULL,
    parent_id  BIGINT REFERENCES requests(id),   -- the request this one changes
    text       TEXT NOT NULL,
    intent     JSONB,
    status     TEXT NOT NULL DEFAULT 'working',  -- working | needs_answer | ready | failed
    question   TEXT,
    notes      JSONB NOT NULL DEFAULT '[]',      -- things the user should know, e.g. "no AI key"
    shown_ids  BIGINT[] NOT NULL DEFAULT '{}',   -- houses shown, so we can say why one was dropped later
    trace_id   TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============ ACTION PLANE ============

CREATE TABLE IF NOT EXISTS call_jobs (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id       BIGINT NOT NULL REFERENCES requests(id),
    broker_key       TEXT NOT NULL,       -- phone number, or listing:ID when we have no number
    provider         TEXT NOT NULL CHECK (provider IN ('simulated', 'twilio')),
    questions        JSONB NOT NULL,      -- exact text the user approves; never edited afterwards
    state            TEXT NOT NULL DEFAULT 'needs_approval' CHECK (state IN
                       ('needs_approval', 'queued', 'calling', 'extracting', 'done', 'failed')),
    idempotency_key  TEXT NOT NULL UNIQUE,
    provider_call_id TEXT,
    approved_at      TIMESTAMPTZ,
    attempts         INT NOT NULL DEFAULT 0,    -- how often we dialled
    failures         INT NOT NULL DEFAULT 0,    -- errors in a row in the current step
    run_after        TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_until     TIMESTAMPTZ,
    last_error       TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- The database itself refuses to queue or call without an approval.
    CONSTRAINT approval_required CHECK (state IN ('needs_approval', 'failed') OR approved_at IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS call_turns (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id     BIGINT NOT NULL REFERENCES call_jobs(id),
    speaker    TEXT NOT NULL CHECK (speaker IN ('agent', 'broker')),
    question_no INT,                      -- which approved question this turn asks or answers
    text       TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The pretend phone network used by SimulatedCall. Not our workflow state:
-- it plays the part of the outside world (what Twilio would remember).
CREATE TABLE IF NOT EXISTS simulated_calls (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    call_key   TEXT NOT NULL UNIQUE,
    job_id     BIGINT NOT NULL REFERENCES call_jobs(id),
    status     TEXT NOT NULL DEFAULT 'ringing' CHECK (status IN
                 ('ringing', 'in_progress', 'ended', 'no_answer')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============ TRACES ============

CREATE TABLE IF NOT EXISTS traces (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS trace_steps (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trace_id    TEXT NOT NULL REFERENCES traces(id),
    name        TEXT NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    duration_ms INT NOT NULL,
    tokens_in   INT NOT NULL DEFAULT 0,
    tokens_out  INT NOT NULL DEFAULT 0,
    error       TEXT,
    detail      JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS trace_steps_trace ON trace_steps (trace_id, id);

-- ============ OPTIONAL: vague wishes ("peaceful area") ============

CREATE EXTENSION IF NOT EXISTS vector;
-- No fixed vector size, so the embedding model can change in .env. We compare a few hundred
-- filtered houses at most, so an index is not needed.
CREATE TABLE IF NOT EXISTS listing_vectors (
    listing_id BIGINT PRIMARY KEY REFERENCES listings(id),
    model      TEXT NOT NULL,
    embedding  vector NOT NULL
);
ALTER TABLE requests ADD COLUMN IF NOT EXISTS wish_vector vector;

-- ============ CHAT OVER 99ACRES LISTINGS ============

ALTER TABLE listings ADD COLUMN IF NOT EXISTS bathrooms INT;
ALTER TABLE listings ADD COLUMN IF NOT EXISTS rate_sqft INT;        -- rupees per sq ft, as the listing states it

-- One row per question in the chat. "compare the first two" looks at the cards of the row before.
CREATE TABLE IF NOT EXISTS asks (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id    TEXT NOT NULL,
    text       TEXT NOT NULL,
    answer     TEXT NOT NULL,
    cards      JSONB NOT NULL,
    trace_id   TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS asks_chat ON asks (chat_id, id);

-- What the AI found about a vague wish ("big washroom") in one home's text. The quote was checked by code.
CREATE TABLE IF NOT EXISTS wish_checks (
    listing_id BIGINT NOT NULL REFERENCES listings(id),
    wish       TEXT NOT NULL,
    text_hash  TEXT NOT NULL,        -- the text that was read; a changed text is read again
    verdict    TEXT NOT NULL CHECK (verdict IN ('yes', 'hint', 'no', 'not_mentioned')),
    quote      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (listing_id, wish),
    CHECK (verdict = 'not_mentioned' OR quote <> '')
);
