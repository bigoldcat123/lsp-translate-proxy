use std::{env, process::Stdio};

use anyhow::{Result, ensure};
use tokio::process::Command;

const CHILD_MARKER: &str = "LSP_TRANSLATE_PROXY_CHILD";

pub fn server_command() -> Result<(Command, bool)> {
    // Also catches recursion through PATH, symlinks and wrapper scripts.
    ensure!(
        env::var_os(CHILD_MARKER).is_none(),
        "recursive server launch: set LSP_TRANSLATE_SERVER to the real rust-analyzer"
    );
    let program = env::var_os("LSP_TRANSLATE_SERVER").unwrap_or_else(|| "rust-analyzer".into());
    let mut args = env::args_os().skip(1).peekable();
    let probe = args
        .peek()
        .and_then(|s| s.to_str())
        .is_some_and(|s| matches!(s, "--version" | "-V" | "--help" | "-h"));

    let mut command = Command::new(&program);
    command
        .args(args)
        .env_remove("LSP_TRANSLATE_API_KEY")
        .env_remove("OPENAI_API_KEY")
        .env(CHILD_MARKER, "1")
        .stderr(Stdio::inherit())
        .kill_on_drop(true);
    if !probe {
        command.stdin(Stdio::piped()).stdout(Stdio::piped());
    }
    Ok((command, probe))
}
