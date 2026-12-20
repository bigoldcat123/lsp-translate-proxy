# lsp-translate-proxy

在编辑器里查看 Rust 函数、类型或方法的悬停文档时，`lsp-translate-proxy` 会把 `rust-analyzer` 提供的英文说明翻译成简体中文。代码补全、跳转和诊断等功能照常使用。

首次悬停通常会先显示原文。翻译在后台完成，当前浮窗不会自动刷新。**移开鼠标，稍后再次悬停**即可查看已缓存的译文。

## 1. 构建代理

安装 Rust、Cargo 和 `rust-analyzer` 后，在仓库根目录运行以下命令。

```sh
cargo build --release --locked
./target/release/lsp-translate-proxy --version
```

看到 `rust-analyzer` 的版本号，说明代理可以正常启动它。如果系统找不到 `rust-analyzer`，将环境变量 `LSP_TRANSLATE_SERVER` 设为它的可执行文件绝对路径。

## 2. 配置翻译服务

选择支持 OpenAI Chat Completions 的服务，按服务商提供的信息设置以下三个环境变量。

```sh
export OPENAI_BASE_URL="https://api.example.com/v1"
export OPENAI_MODEL="你的模型名称"
export OPENAI_API_KEY="你的 API 密钥"
```

将示例地址替换为服务的 HTTPS 基础地址，省略末尾的 `/chat/completions`。本机服务也可以使用 HTTP，例如 `http://localhost:8080/v1`。

翻译服务会收到悬停文档片段，其中可能包含代码和标识符。调用可能产生费用，原文和译文默认会缓存在本机。请勿将密钥提交到仓库。

## 3. 接入编辑器

在编辑器的 Rust 语言服务器设置中，填写代理程序的绝对路径，保留原有启动参数。

以 VS Code 的 rust-analyzer 扩展为例，在用户设置 `settings.json` 中添加以下配置，并替换为实际路径。

```json
{
  "rust-analyzer.server.path": "/绝对路径/lsp-translate-proxy/target/release/lsp-translate-proxy"
}
```

完全退出编辑器，再从设置了环境变量的终端启动。如果从桌面启动 VS Code，也可以通过用户设置中的 `rust-analyzer.server.extraEnv` 传入这些变量。

打开 Rust 项目，将鼠标悬停在 `Vec` 或 `Option` 上，稍后再次悬停查看中文文档。若始终只显示原文，请检查编辑器是否读到了三个环境变量，以及服务地址、模型名称和密钥是否正确。

## 4. 配置翻译缓存（可选）

代理默认将翻译缓存保存在当前用户的 SQLite 数据库中。同一用户的多个项目共用该文件。

| 操作系统 | 默认缓存文件路径 |
| --- | --- |
| Windows | `%LOCALAPPDATA%\lsp-translate-proxy\translations.db` |
| Linux | `~/.cache/lsp-translate-proxy/translations.db` |
| macOS | `~/Library/Caches/lsp-translate-proxy/translations.db` |

在 Linux 上，如果 `XDG_CACHE_HOME` 是绝对路径，默认缓存文件为 `$XDG_CACHE_HOME/lsp-translate-proxy/translations.db`。

三个平台都可以通过环境变量 `LSP_TRANSLATE_CACHE_PATH` 覆盖默认路径。建议使用包含文件名的绝对路径。代理会自动创建缺失的父目录和数据库文件。

**Windows（PowerShell）**

```powershell
$env:LSP_TRANSLATE_CACHE_PATH = "$HOME\lsp-cache\translations.db"
```

**Linux 和 macOS（Bash 或 Zsh）**

```sh
export LSP_TRANSLATE_CACHE_PATH="$HOME/lsp-cache/translations.db"
```

设置后，完全退出编辑器，再从同一终端启动。要恢复默认路径，移除该环境变量或将其设为空字符串，然后重新启动编辑器。
