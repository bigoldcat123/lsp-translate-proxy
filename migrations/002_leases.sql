CREATE TABLE translations_v2 (
    cache_key BLOB PRIMARY KEY NOT NULL CHECK (length(cache_key) = 32),
    source_lang TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    source_text TEXT,
    translated_text TEXT,
    protected_translation TEXT,
    chunk_kind TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    last_accessed_at INTEGER NOT NULL DEFAULT (unixepoch()),
    hit_count INTEGER NOT NULL DEFAULT 0,
    lease_token BLOB,
    lease_expires_at_ms INTEGER,
    CHECK (
        (translated_text IS NULL AND protected_translation IS NULL
         AND lease_token IS NOT NULL AND lease_expires_at_ms IS NOT NULL)
        OR
        (translated_text IS NOT NULL AND protected_translation IS NOT NULL
         AND lease_token IS NULL AND lease_expires_at_ms IS NULL)
    )
);
INSERT INTO translations_v2 (
    cache_key, source_lang, target_lang, source_text, translated_text,
    protected_translation, chunk_kind, strategy_version, model, created_at,
    last_accessed_at, hit_count
)
SELECT cache_key, source_lang, target_lang, source_text, translated_text,
       protected_translation, chunk_kind, strategy_version, model, created_at,
       last_accessed_at, hit_count
FROM translations;

DROP TABLE translations;
ALTER TABLE translations_v2 RENAME TO translations;
CREATE INDEX translations_access ON translations(last_accessed_at)
    WHERE translated_text IS NOT NULL;
PRAGMA user_version = 2;
