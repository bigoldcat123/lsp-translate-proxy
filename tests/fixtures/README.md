# Rust Hover 测试样本

在临时 Cargo 项目中通过 rust-analyzer 0.3.3154 的 `textDocument/hover` 采集，使用未开启标题替换的代理。样本仅保留公开库的签名与文档片段，长文档按段落或完整代码围栏截取。

| 目录 | 样本 | 来源 |
| --- | --- | --- |
| `hover/` | Vec、Option、`Option::as_ref`、Result、Iterator | [Rust 标准库](https://github.com/rust-lang/rust/tree/master/library)，保留 Hover 结果对象中的 `contents` 与 `range` |
| `markdown/` | Arc、transmute | [Rust 标准库](https://github.com/rust-lang/rust/tree/master/library)，提取 Markdown |
| `markdown/` | spawn | [Tokio 1.54.2](https://docs.rs/tokio/1.54.2/tokio/task/fn.spawn.html) |
| `markdown/` | Serialize | [Serde 1.0.230](https://docs.rs/serde/1.0.230/serde/trait.Serialize.html) |

运行 `cargo test --test markdown` 时无需启动语言服务器或访问网络。测试会从样本生成不同换行格式，并检查每个块的原文区间、占位符恢复以及整篇文档的逐字节一致性。
