//! Hover 响应翻译：只处理 `result.contents` 中的 Markdown 文本，
//! 翻译工作直接交给 [`crate::engine::translate`]。

use serde_json::Value;

use crate::{engine, transport::codec::Frame};

/// 翻译一个 Hover 响应帧；没有可翻译内容时保持原始帧不变。
pub async fn translate_frame(frame: &mut Frame) {
    let Ok(mut value) = serde_json::from_slice::<Value>(frame.body()) else {
        return;
    };
    let Some(result) = value.get_mut("result") else {
        return;
    };
    if !translate_result(result).await {
        return;
    }
    if let Ok(body) = serde_json::to_vec(&value) {
        frame.replace_body(body);
    }
}

/// 返回是否真的有内容被改写。
async fn translate_result(result: &mut Value) -> bool {
    let Some(contents) = result.get_mut("contents") else {
        return false;
    };
    match contents {
        Value::String(text) => translate_string(text).await,
        Value::Object(_) => translate_markup(contents).await,
        Value::Array(items) => {
            let mut changed = false;
            for item in items {
                let item_changed = match item {
                    Value::String(text) => translate_string(text).await,
                    Value::Object(_) => translate_markup(item).await,
                    _ => false,
                };
                changed |= item_changed;
            }
            changed
        }
        _ => false,
    }
}

/// LSP `MarkupContent`：只翻译 kind 为 markdown 的 value。
async fn translate_markup(content: &mut Value) -> bool {
    let Some(obj) = content.as_object_mut() else {
        return false;
    };
    if obj.get("kind").and_then(Value::as_str) != Some("markdown") {
        return false;
    }
    let Some(original) = obj
        .get("value")
        .and_then(Value::as_str)
        .map(str::to_owned)
    else {
        return false;
    };
    let translated = engine::translate(&original).await;
    if translated == original {
        return false;
    }
    if let Some(slot) = obj.get_mut("value") {
        *slot = Value::String(translated);
    }
    true
}

async fn translate_string(slot: &mut String) -> bool {
    let original = slot.clone();
    let translated = engine::translate(&original).await;
    if translated == original {
        return false;
    }
    *slot = translated;
    true
}