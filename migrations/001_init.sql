CREATE TABLE IF NOT EXISTS translations (
    cache_key BLOB PRIMARY KEY NOT NULL CHECK (length(cache_key) = 32),
    source_lang TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    source_text TEXT,
    translated_text TEXT NOT NULL,
    protected_translation TEXT NOT NULL,
    chunk_kind TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    last_accessed_at INTEGER NOT NULL DEFAULT (unixepoch()),
    hit_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS translations_access ON translations(last_accessed_at);
PRAGMA user_version = 1;
