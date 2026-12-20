use std::process::ExitCode;

fn main() -> anyhow::Result<ExitCode> {
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let result = runtime.block_on(lsp_translate_proxy::run());
    // Tokio's stdin read can remain blocked even after its async task is cancelled.
    // The child and output queues are already handled by the session at this point.
    runtime.shutdown_background();
    Ok(ExitCode::from(result?.code().unwrap_or(1) as u8))
}
