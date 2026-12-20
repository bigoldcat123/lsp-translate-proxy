//! 翻译引擎对外入口。
//!
//! 目前只导出一个函数 [`translate`]：接收原始 Markdown，拆块后为每个尚无
//! 译文且无人占位的块启动后台翻译任务，随即用数据库此刻已有的译文（缺省
//! 原文）重新组装 Markdown 并立即返回，不等待后台任务。

mod cache;
mod markdown;
mod translation;

use std::env;

const SOURCE_LANG: &str = "en";
const TARGET_LANG: &str = "zh-CN";
const CHUNK_KIND: &str = "text";

fn setting(name: &str) -> Option<String> {
    env::var(name)
        .ok()
        .map(|value| value.trim().to_owned())
        .filter(|value| !value.is_empty())
}

fn cache_key(chunk: &str, version: &str) -> [u8; 32] {
    let mut hasher = blake3::Hasher::new();
    for field in [chunk, SOURCE_LANG, TARGET_LANG, CHUNK_KIND, version] {
        hasher.update(&(field.len() as u64).to_le_bytes());
        hasher.update(field.as_bytes());
    }
    *hasher.finalize().as_bytes()
}

/// 只有包含自然语言字符的块才需要翻译；纯分隔线、空白、标点等直接保留原文。
fn needs_translation(chunk: &str) -> bool {
    chunk.chars().any(char::is_alphabetic)
}

fn lease_ms() -> i64 {
    let timeout = setting("LSP_TRANSLATE_REQUEST_TIMEOUT_MS")
        .and_then(|value| value.parse::<i64>().ok())
        .filter(|value| (1..=120_000).contains(value))
        .unwrap_or(10_000);
    let default = 60_000.max(timeout + 2_000);
    setting("LSP_TRANSLATE_LEASE_MS")
        .and_then(|value| value.parse::<i64>().ok())
        .filter(|value| (1..=3_600_000).contains(value))
        .unwrap_or(default)
}

/// 翻译一段 Markdown 并立即返回组装后的 Markdown。
///
/// 流程：
/// 1. `markdown::parse` 拆成字符串块；
/// 2. 对每块查库：已有译文或有效占位则跳过；否则原子占位并 `spawn`
///    独立任务翻译、写库；
/// 3. 不等后台任务，直接查库取当前可用译文，缺失的块用原文，
///    再 `markdown::assemble` 拼接返回。
pub async fn translate(input: &str) -> String {
    if input.is_empty()
        || setting("LSP_TRANSLATE_ENABLED").as_deref() == Some("0")
        || setting("LSP_TRANSLATE_CACHE_ENABLED").as_deref() == Some("0")
    {
        return input.to_owned();
    }

    let chunks = markdown::parse(input);
    if !chunks.iter().any(|chunk| needs_translation(chunk)) {
        return input.to_owned();
    }

    let Ok(cache) = cache::shared().await else {
        return input.to_owned();
    };

    let version = setting("LSP_TRANSLATE_STRATEGY_VERSION").unwrap_or_else(|| "v1".into());
    let model = setting("OPENAI_MODEL").unwrap_or_default();
    let store_source = setting("LSP_TRANSLATE_STORE_SOURCE").as_deref() != Some("0");
    let lease = lease_ms();

    let mut keys = Vec::with_capacity(chunks.len());
    for chunk in &chunks {
        let key = cache_key(chunk, &version);
        keys.push(key);
        if !needs_translation(chunk) {
            continue;
        }
        let source = store_source.then_some(chunk.as_str());
        match cache
            .claim(&key, source, &model, CHUNK_KIND, &version, lease)
            .await
        {
            Ok(cache::Claim::Acquired(token)) => {
                let text = chunk.clone();
                tokio::spawn(async move {
                    let translated = translation::translate(&text).await;
                    if translated == text || translated.trim().is_empty() {
                        // 翻译失败/被禁用/没有变化：释放占位，后续可重试。
                        let _ = cache.release(&key, &token).await;
                        return;
                    }
                    match cache.complete(&key, &token, &translated).await {
                        Ok(true) => {}
                        // 占位已过期或被接管：不覆盖新主人，尝试释放自己的旧占位。
                        _ => {
                            let _ = cache.release(&key, &token).await;
                        }
                    }
                });
            }
            Ok(cache::Claim::Ready) | Ok(cache::Claim::Busy) | Err(_) => {}
        }
    }
    // 只使用此刻数据库里已有的译文；后台任务的结果留给后续请求。
    let mut translated_chunks = Vec::with_capacity(chunks.len());
    for (chunk, key) in chunks.iter().zip(&keys) {
        let translated = if needs_translation(chunk) {
            cache
                .get(key)
                .await
                .ok()
                .flatten()
                .and_then(|row| row.translated_text)
                .filter(|text| !text.is_empty())
        } else {
            None
        };
        translated_chunks.push(translated.unwrap_or_else(|| chunk.clone()));
    }
    markdown::assemble(&translated_chunks)
}
