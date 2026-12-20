//! 最小 LSP 双向透传会话：只记录 hover 请求 ID，只截停对应的 hover 响应。

use std::{
    collections::HashSet,
    process::ExitStatus,
    sync::{Arc, Mutex},
};

use anyhow::{Context, Result, anyhow};
use serde_json::Value;
use tokio::{
    io::{AsyncWriteExt, BufReader},
    process::Child,
};

use super::super::{
    hover, transport::codec::read_frame, transport::message::Id, transport::process::server_command,
};

type PendingHovers = Arc<Mutex<HashSet<Id>>>;

/// 观察客户端发给服务端的消息：记录 hover 请求，取消时移除。
fn observe_client(pending: &PendingHovers, body: &[u8]) {
    let Ok(message) = serde_json::from_slice::<Value>(body) else {
        return;
    };
    match message.get("method").and_then(Value::as_str) {
        Some("textDocument/hover") => {
            if let Some(id) = message.get("id").and_then(Id::from_value) {
                pending.lock().unwrap().insert(id);
            }
        }
        Some("$/cancelRequest") => {
            if let Some(id) = message
                .get("params")
                .and_then(|params| params.get("id"))
                .and_then(Id::from_value)
            {
                pending.lock().unwrap().remove(&id);
            }
        }
        _ => {}
    }
}

/// 服务端消息若是某个 hover 请求的响应，则移出记录并返回 true。
fn take_hover_response(pending: &PendingHovers, message: &Value) -> bool {
    if message.get("method").is_some() {
        return false;
    }
    let Some(id) = message.get("id").and_then(Id::from_value) else {
        return false;
    };
    pending.lock().unwrap().remove(&id)
}

async fn session(child: &mut Child) -> Result<ExitStatus> {
    let pending: PendingHovers = Arc::default();
    let mut child_stdin = child.stdin.take().context("missing rust-analyzer stdin")?;
    let child_stdout = child
        .stdout
        .take()
        .context("missing rust-analyzer stdout")?;

    // 客户端 -> 服务端：原样转发，只记录 hover 请求。
    let pending_in = pending.clone();
    let mut client_task = tokio::spawn(async move {
        let mut reader = BufReader::new(tokio::io::stdin());
        while let Some(frame) = read_frame(&mut reader)
            .await
            .context("reading from client")?
        {
            observe_client(&pending_in, frame.body());
            child_stdin
                .write_all(&frame.bytes)
                .await
                .context("writing to rust-analyzer")?;
            child_stdin
                .flush()
                .await
                .context("flushing to rust-analyzer")?;
        }
        Ok::<(), anyhow::Error>(())
    });

    // 服务端 -> 客户端：只改写 hover 响应，其余原样转发。
    let pending_out = pending.clone();
    let mut server_task = tokio::spawn(async move {
        let mut reader = BufReader::new(child_stdout);
        let mut stdout = tokio::io::stdout();
        while let Some(mut frame) = read_frame(&mut reader)
            .await
            .context("reading from rust-analyzer")?
        {
            if let Ok(message) = serde_json::from_slice::<Value>(frame.body())
                && take_hover_response(&pending_out, &message)
            {
                hover::translate_frame(&mut frame).await;
            }
            stdout
                .write_all(&frame.bytes)
                .await
                .context("writing to client")?;
            stdout.flush().await.context("flushing to client")?;
        }
        Ok::<(), anyhow::Error>(())
    });

    let mut status = None;
    let mut client_done = false;
    let mut server_done = false;
    let outcome: Result<ExitStatus> = loop {
        tokio::select! {
            result = child.wait(), if status.is_none() => {
                match result {
                    Ok(exit) => {
                        status = Some(exit);
                        if server_done {
                            break Ok(exit);
                        }
                    }
                    Err(error) => break Err(error).context("waiting for rust-analyzer"),
                }
            }
            result = &mut client_task, if !client_done => {
                client_done = true;
                match result {
                    Ok(Ok(())) => {}
                    Ok(Err(error)) => break Err(error),
                    Err(error) => break Err(anyhow!("client task failed: {error}")),
                }
            }
            result = &mut server_task, if !server_done => {
                server_done = true;
                match result {
                    Ok(Ok(())) => {}
                    Ok(Err(error)) => break Err(error),
                    Err(error) => break Err(anyhow!("server task failed: {error}")),
                }
                if let Some(exit) = status {
                    break Ok(exit);
                }
            }
        }
    };

    client_task.abort();
    server_task.abort();
    outcome
}

pub async fn run() -> Result<ExitStatus> {
    let (mut command, probe) = server_command()?;
    if probe {
        return command
            .status()
            .await
            .context("running rust-analyzer probe");
    }
    let mut child = command
        .spawn()
        .context("starting rust-analyzer (set LSP_TRANSLATE_SERVER to its executable path)")?;
    let result = session(&mut child).await;
    if result.is_err() {
        let _ = child.kill().await;
        let _ = child.wait().await;
    }
    result
}
