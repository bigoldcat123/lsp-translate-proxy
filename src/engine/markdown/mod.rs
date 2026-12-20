//! 极简 Markdown 分块。
//!
//! 对外只有两个函数：
//! - [`parse`]：把 Markdown 字符串按顶层块切成字符串块；
//! - [`assemble`]：把字符串块按给定顺序直接拼接成一个字符串。
//!
//! 没有占位符、没有校验、没有结构化类型。

use pulldown_cmark::{Event, Options, Parser};

/// 将 Markdown 字符串切分为块，每个块都是原文档的一段原始字符串。
///
/// 块按顶层 Markdown 元素（标题、段落、列表、代码块、表格等）划分，
/// 元素之间的空白会并入前一个块。满足：
/// `assemble(&parse(markdown)) == markdown`。
pub fn parse(markdown: &str) -> Vec<String> {
    if markdown.is_empty() {
        return Vec::new();
    }

    let options = Options::ENABLE_TABLES
        | Options::ENABLE_STRIKETHROUGH
        | Options::ENABLE_MATH
        | Options::ENABLE_TASKLISTS
        | Options::ENABLE_FOOTNOTES;

    let mut chunks = Vec::new();
    let mut cursor = 0;
    let mut depth = 0usize;

    for (event, span) in Parser::new_ext(markdown, options).into_offset_iter() {
        match event {
            Event::Start(_) => depth += 1,
            Event::End(_) => {
                depth -= 1;
                if depth == 0 {
                    chunks.push(markdown[cursor..span.end].to_string());
                    cursor = span.end;
                }
            }
            Event::Rule if depth == 0 => {
                chunks.push(markdown[cursor..span.end].to_string());
                cursor = span.end;
            }
            _ => {}
        }
    }

    // 纯空白等没有产生元素的输入：整体作为一块。
    if cursor < markdown.len() {
        match chunks.last_mut() {
            Some(last) => last.push_str(&markdown[cursor..]),
            None => chunks.push(markdown.to_string()),
        }
    }

    chunks
}

/// 按给定顺序直接拼接所有块。
pub fn assemble<S: AsRef<str>>(chunks: &[S]) -> String {
    let capacity = chunks.iter().map(|chunk| chunk.as_ref().len()).sum();
    let mut output = String::with_capacity(capacity);
    for chunk in chunks {
        output.push_str(chunk.as_ref());
    }
    output
}
