//! SQLite 译文缓存。进程内共享连接池，进程间通过数据库中的占位令牌协调。

use std::{
    path::{Path, PathBuf},
    time::Duration,
};

use anyhow::{Context, Result};
use directories::BaseDirs;
use sqlx::{
    Executor, SqlitePool,
    sqlite::{SqliteConnectOptions, SqliteJournalMode, SqlitePoolOptions, SqliteSynchronous},
};
use tokio::sync::OnceCell;

const SCHEMA_VERSION: i64 = 2;
static CACHE: OnceCell<Cache> = OnceCell::const_new();

pub(super) struct Cache {
    pool: SqlitePool,
}

pub(super) async fn shared() -> Result<&'static Cache> {
    CACHE
        .get_or_try_init(|| async { Cache::open(&db_path()?).await })
        .await
}

/// `translations` 表的一行。
#[derive(Clone, Debug, PartialEq, Eq, sqlx::FromRow)]
pub struct Translation {
    /// 分块内容哈希，固定 32 字节。
    #[sqlx(try_from = "Vec<u8>")]
    pub cache_key: [u8; 32],
    pub source_lang: String,
    pub target_lang: String,
    /// 原文；`LSP_TRANSLATE_STORE_SOURCE=0` 时为空。
    pub source_text: Option<String>,
    /// 已恢复受保护内容的译文；占位期间为空。
    pub translated_text: Option<String>,
    /// 保留占位符的译文；占位期间为空。
    pub protected_translation: Option<String>,
    pub chunk_kind: String,
    pub strategy_version: String,
    pub model: String,
    /// Unix 秒。
    pub created_at: i64,
    /// Unix 秒。
    pub last_accessed_at: i64,
    pub hit_count: i64,
    /// 当前翻译任务的所有权令牌；占位期间非空。
    pub lease_token: Option<Vec<u8>>,
    /// 占位过期时间，Unix 毫秒。
    pub lease_expires_at_ms: Option<i64>,
}

/// 占位检查结果，仅供 crate 内 engine 使用。
pub(crate) enum Claim {
    /// 已有完成的译文。
    Ready,
    /// 没有译文，但已被有效占位（或状态异常），本次不翻译。
    Busy,
    /// 本调用成功占到占位，附带所有权令牌。
    Acquired(Vec<u8>),
}

impl Cache {
    async fn open(path: &Path) -> Result<Self> {
        ensure_parent(path)?;
        let options = SqliteConnectOptions::new()
            .filename(path)
            .create_if_missing(true)
            .busy_timeout(Duration::from_millis(40))
            .journal_mode(SqliteJournalMode::Wal)
            .synchronous(SqliteSynchronous::Normal);

        // 多个编辑器首次启动时，切换 WAL 或迁移表结构可能遇到锁竞争。
        for attempt in 0..=3 {
            match Self::connect(options.clone()).await {
                Ok(cache) => return Ok(cache),
                Err(err) if attempt < 3 && is_locked(&err) => {
                    tokio::time::sleep(Duration::from_millis(10 << attempt)).await;
                }
                Err(err) => {
                    return Err(err)
                        .with_context(|| format!("cache: cannot initialize {}", path.display()));
                }
            }
        }
        unreachable!("the final attempt returns")
    }

    async fn connect(options: SqliteConnectOptions) -> Result<Self> {
        let pool = SqlitePoolOptions::new()
            .max_connections(4)
            .connect_with(options)
            .await?;
        migrate(&pool).await?;
        Ok(Self { pool })
    }

    pub(super) async fn get(&self, cache_key: &[u8; 32]) -> Result<Option<Translation>> {
        sqlx::query_as("SELECT * FROM translations WHERE cache_key = ?1")
            .bind(cache_key.as_slice())
            .fetch_optional(&self.pool)
            .await
            .context("cache: query translation failed")
    }

    /// 已完成或有效占位只需读。写入时再次判断过期条件，避免并发接管。
    pub(super) async fn claim(
        &self,
        cache_key: &[u8; 32],
        source: Option<&str>,
        model: &str,
        chunk_kind: &str,
        strategy_version: &str,
        lease_ms: i64,
    ) -> Result<Claim> {
        let ready = sqlx::query_scalar::<_, bool>(
            "SELECT translated_text IS NOT NULL AND translated_text <> ''
             FROM translations WHERE cache_key = ?1
             AND (translated_text IS NOT NULL
                  OR lease_expires_at_ms > CAST(unixepoch('subsec') * 1000 AS INTEGER))",
        )
        .bind(cache_key.as_slice())
        .fetch_optional(&self.pool)
        .await?;
        if let Some(ready) = ready {
            return Ok(if ready { Claim::Ready } else { Claim::Busy });
        }

        // 一条语句原子插入或接管。读写之间若已有其他任务抢先占位，条件不成立。
        let token = sqlx::query_scalar(
            "INSERT INTO translations
             (cache_key, source_lang, target_lang, source_text, chunk_kind,
              strategy_version, model, lease_token, lease_expires_at_ms)
             VALUES (?1, 'en', 'zh-CN', ?2, ?3, ?4, ?5, randomblob(16),
                     CAST(unixepoch('subsec') * 1000 AS INTEGER) + ?6)
             ON CONFLICT(cache_key) DO UPDATE SET
                source_text = excluded.source_text, model = excluded.model,
                chunk_kind = excluded.chunk_kind, strategy_version = excluded.strategy_version,
                lease_token = excluded.lease_token, lease_expires_at_ms = excluded.lease_expires_at_ms,
                created_at = unixepoch(), last_accessed_at = unixepoch(), hit_count = 0
             WHERE translations.translated_text IS NULL
               AND translations.lease_expires_at_ms <= CAST(unixepoch('subsec') * 1000 AS INTEGER)
             RETURNING lease_token",
        )
        .bind(cache_key.as_slice())
        .bind(source)
        .bind(chunk_kind)
        .bind(strategy_version)
        .bind(model)
        .bind(lease_ms)
        // 读完 RETURNING（至多一行），确保写入成功后再启动后台任务。
        .fetch_all(&self.pool)
        .await
        .context("cache: claim translation failed")?
        .pop();
        Ok(token.map_or(Claim::Busy, Claim::Acquired))
    }

    /// 仅允许持有有效令牌的任务写回。
    pub(super) async fn complete(
        &self,
        cache_key: &[u8; 32],
        token: &[u8],
        translated: &str,
    ) -> Result<bool> {
        let result = sqlx::query(
            "UPDATE translations SET translated_text = ?1, protected_translation = ?1,
             lease_token = NULL, lease_expires_at_ms = NULL, last_accessed_at = unixepoch()
             WHERE cache_key = ?2 AND lease_token = ?3 AND translated_text IS NULL
             AND lease_expires_at_ms > CAST(unixepoch('subsec') * 1000 AS INTEGER)",
        )
        .bind(translated)
        .bind(cache_key.as_slice())
        .bind(token)
        .execute(&self.pool)
        .await
        .context("cache: complete translation failed")?;
        Ok(result.rows_affected() > 0)
    }

    /// 仅释放本任务的占位，后续请求可以重试。
    pub(super) async fn release(&self, cache_key: &[u8; 32], token: &[u8]) -> Result<bool> {
        let result = sqlx::query(
            "DELETE FROM translations
             WHERE cache_key = ?1 AND lease_token = ?2 AND translated_text IS NULL",
        )
        .bind(cache_key.as_slice())
        .bind(token)
        .execute(&self.pool)
        .await
        .context("cache: release lease failed")?;
        Ok(result.rows_affected() > 0)
    }
}

fn is_locked(err: &anyhow::Error) -> bool {
    // SQLite 扩展错误码低 8 位为主错误码，5 和 6 分别为 SQLITE_BUSY 和 SQLITE_LOCKED。
    err.downcast_ref::<sqlx::Error>()
        .and_then(sqlx::Error::as_database_error)
        .and_then(|err| err.code())
        .and_then(|code| code.parse::<i32>().ok())
        .is_some_and(|code| matches!(code & 0xff, 5 | 6))
}

fn db_path() -> Result<PathBuf> {
    if let Some(path) = std::env::var_os("LSP_TRANSLATE_CACHE_PATH").filter(|v| !v.is_empty()) {
        return Ok(PathBuf::from(path));
    }
    let dirs = BaseDirs::new().context("cache: cannot determine user cache directory")?;
    Ok(dirs.cache_dir().join("lsp-translate-proxy/translations.db"))
}

fn ensure_parent(path: &Path) -> Result<()> {
    let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) else {
        return Ok(());
    };
    let mut builder = std::fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder
        .create(parent)
        .with_context(|| format!("cache: cannot create directory {}", parent.display()))
}

async fn migrate(pool: &SqlitePool) -> Result<()> {
    let version = sqlx::query_scalar::<_, i64>("PRAGMA user_version")
        .fetch_one(pool)
        .await?;
    if version == SCHEMA_VERSION {
        return Ok(());
    }

    // 获取写锁后重新检查，其他进程可能已完成迁移。
    let mut tx = pool.begin_with("BEGIN IMMEDIATE").await?;
    let version = sqlx::query_scalar::<_, i64>("PRAGMA user_version")
        .fetch_one(&mut *tx)
        .await?;
    if version == 0 {
        tx.execute(include_str!("../../../migrations/001_init.sql"))
            .await?;
    }
    match version {
        0 | 1 => {
            tx.execute(include_str!("../../../migrations/002_leases.sql"))
                .await?;
        }
        SCHEMA_VERSION => {}
        _ => anyhow::bail!("cache: unsupported schema version {version}"),
    }
    tx.commit().await?;
    Ok(())
}

#[cfg(test)]
#[path = "../../../tests/unit/cache.rs"]
mod tests;
