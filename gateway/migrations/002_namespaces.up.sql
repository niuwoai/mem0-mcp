CREATE TABLE IF NOT EXISTS namespaces (
    id TEXT PRIMARY KEY NOT NULL,
    display_name TEXT NOT NULL,
    note TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    deleted_at INTEGER CHECK (deleted_at IS NULL OR archived = 1)
);
