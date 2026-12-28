CREATE TABLE IF NOT EXISTS token_state (
    id TEXT PRIMARY KEY NOT NULL REFERENCES api_tokens(id),
    disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
    last_used_at INTEGER,
    calls INTEGER NOT NULL DEFAULT 0 CHECK (calls >= 0),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
