//! 极简翻译接口：对外只有 [`translate`]。
//!
//! 传入一个字符串，返回翻译后的字符串。配置从环境变量读取；未配置、
//! 请求失败、返回为空等情况一律原样返回输入。不依赖 cache 或项目内其他模块。

use std::{env, time::Duration};

use reqwest::{Client, Url, header::HeaderValue, redirect::Policy};
use serde_json::{Value, json};

const PROMPT: &str = "你是 Rust 技术文档翻译器。请把用户提供的 Markdown 片段翻译成自然、简洁的简体中文。\
只翻译自然语言；Markdown 语法、代码、代码块、链接地址、Rust 标识符和技术术语保持不变。\
只输出翻译后的片段本身，不要添加解释、前缀或多余内容。";

fn setting(name: &str) -> Option<String> {
    env::var(name)
        .ok()
        .map(|value| value.trim().to_owned())
        .filter(|value| !value.is_empty())
}

fn enabled() -> bool {
    setting("LSP_TRANSLATE_ENABLED").as_deref() != Some("0")
}

fn request_timeout() -> Duration {
    let millis = setting("LSP_TRANSLATE_REQUEST_TIMEOUT_MS")
        .and_then(|value| value.parse::<u64>().ok())
        .filter(|value| (1..=120_000).contains(value))
        .unwrap_or(10_000);
    Duration::from_millis(millis)
}

fn endpoint(base: &str) -> Option<Url> {
    let mut url = Url::parse(base).ok()?;
    let local = matches!(url.host_str(), Some("localhost" | "127.0.0.1" | "[::1]"));
    if !(url.scheme() == "https" || local && url.scheme() == "http")
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return None;
    }
    url.path_segments_mut()
        .ok()?
        .pop_if_empty()
        .extend(["chat", "completions"]);
    Some(url)
}

/// 向 OpenAI 兼容接口请求一次翻译。任何失败返回 `None`。
async fn request(text: &str) -> Option<String> {
    let base = setting("OPENAI_BASE_URL")?;
    let model = setting("OPENAI_MODEL")?;
    let key = setting("OPENAI_API_KEY")?;
    let url = endpoint(&base)?;

    let mut auth = HeaderValue::from_str(&format!("Bearer {key}")).ok()?;
    auth.set_sensitive(true);
    let client = Client::builder()
        .redirect(Policy::none())
        .timeout(request_timeout())
        .build()
        .ok()?;

    let mut body = json!({
        "model": model,
        "stream": false,
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": text}
        ]
    });
    if url.host_str() == Some("token-plan.maas.qianwenaiapi.com") {
        body["enable_thinking"] = false.into();
    }

    let response = client
        .post(url)
        .header(reqwest::header::AUTHORIZATION, auth)
        .json(&body)
        .send()
        .await
        .ok()?;
    if !response.status().is_success() {
        return None;
    }
    let value: Value = response.json().await.ok()?;
    let content = value["choices"][0]["message"]["content"].as_str()?.trim();
    (!content.is_empty()).then(|| content.to_owned())
}

/// 把传入的字符串翻译为简体中文并返回；失败时原样返回。
///
/// 会保留输入首尾的空白，以便配合 Markdown 分块直接拼接。
pub async fn translate(text: &str) -> String {
    if !enabled() {
        return text.to_owned();
    }
    let core = text.trim();
    if core.is_empty() {
        return text.to_owned();
    }
    let prefix_len = text.len() - text.trim_start().len();
    let prefix = &text[..prefix_len];
    let suffix = &text[prefix_len + core.len()..];
    match request(core).await {
        Some(translated) => format!("{prefix}{translated}{suffix}"),
        None => text.to_owned(),
    }
}
