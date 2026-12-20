use super::*;

const KEY: [u8; 32] = [42; 32];

async fn claim(cache: &Cache) -> Result<Claim> {
    cache
        .claim(&KEY, Some("Hello"), "mock", "text", "v1", 60_000)
        .await
}

#[tokio::test]
async fn concurrent_pools_share_one_lease_and_read_under_writer_lock() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("nested/cache.db");
    let (a, b) = tokio::try_join!(Cache::open(&path), Cache::open(&path))?;
    let mode: String = sqlx::query_scalar("PRAGMA journal_mode")
        .fetch_one(&a.pool)
        .await?;
    assert_eq!(mode, "wal");

    let token = match tokio::try_join!(claim(&a), claim(&b))? {
        (Claim::Acquired(token), Claim::Busy) | (Claim::Busy, Claim::Acquired(token)) => token,
        _ => panic!("expected exactly one lease owner"),
    };
    assert_eq!(token.len(), 16);
    let pending = a.get(&KEY).await?.unwrap();
    assert_eq!(pending.cache_key, KEY);
    assert_eq!(pending.source_text.as_deref(), Some("Hello"));
    assert_eq!(pending.lease_token.as_ref(), Some(&token));
    assert!(pending.translated_text.is_none());
    assert!(a.complete(&KEY, &token, "你好").await?);
    assert!(!a.release(&KEY, &token).await?);

    let lock = a.pool.begin_with("BEGIN IMMEDIATE").await?;
    assert!(matches!(claim(&b).await?, Claim::Ready));
    let row = b.get(&KEY).await?.unwrap();
    assert_eq!(row.translated_text.as_deref(), Some("你好"));
    assert_eq!(row.protected_translation, row.translated_text);
    assert_eq!((row.lease_token, row.lease_expires_at_ms), (None, None));
    lock.rollback().await?;
    Ok(())
}

#[tokio::test]
async fn expired_owner_cannot_change_replacement_and_release_allows_retry() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let cache = Cache::open(&dir.path().join("cache.db")).await?;
    let Claim::Acquired(old) = claim(&cache).await? else {
        panic!("expected lease")
    };
    sqlx::query("UPDATE translations SET lease_expires_at_ms = 0")
        .execute(&cache.pool)
        .await?;
    assert!(!cache.complete(&KEY, &old, "过期译文").await?);
    let Claim::Acquired(new) = cache.claim(&KEY, None, "new", "text", "v1", 60_000).await? else {
        panic!("expected takeover");
    };
    assert_ne!(old, new);
    assert!(!cache.complete(&KEY, &old, "旧译文").await?);
    assert!(!cache.release(&KEY, &old).await?);
    let pending = cache.get(&KEY).await?.unwrap();
    assert_eq!(pending.model, "new");
    assert_eq!(pending.source_text, None);
    assert_eq!(pending.lease_token.as_ref(), Some(&new));
    assert!(cache.release(&KEY, &new).await?);
    assert!(cache.get(&KEY).await?.is_none());
    assert!(matches!(claim(&cache).await?, Claim::Acquired(_)));
    Ok(())
}

#[tokio::test]
async fn migrate_v1_and_reopen_without_losing_translations() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("cache.db");
    let opts = SqliteConnectOptions::new()
        .filename(&path)
        .create_if_missing(true);
    let pool = SqlitePool::connect_with(opts).await?;
    pool.execute(include_str!("../../migrations/001_init.sql"))
        .await?;
    sqlx::query(
        "INSERT INTO translations (cache_key, source_lang, target_lang, translated_text,
         protected_translation, chunk_kind, strategy_version, model, hit_count)
         VALUES (?1, 'en', 'zh-CN', '已有译文', '已有译文', 'text', 'v1', 'mock', 42)",
    )
    .bind(KEY.as_slice())
    .execute(&pool)
    .await?;
    pool.close().await;

    for _ in 0..2 {
        let cache = Cache::open(&path).await?;
        let version: i64 = sqlx::query_scalar("PRAGMA user_version")
            .fetch_one(&cache.pool)
            .await?;
        assert_eq!(version, SCHEMA_VERSION);
        let row = cache.get(&KEY).await?.unwrap();
        assert_eq!(row.translated_text.as_deref(), Some("已有译文"));
        assert_eq!(row.hit_count, 42);
        assert!(row.lease_token.is_none());
        cache.pool.close().await;
    }
    Ok(())
}
