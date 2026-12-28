CREATE TABLE IF NOT EXISTS export_jobs (
    id TEXT PRIMARY KEY NOT NULL,
    options TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued','running','done','failed','expired')),
    progress INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    updated_at INTEGER NOT NULL DEFAULT (unixepoch())
);
