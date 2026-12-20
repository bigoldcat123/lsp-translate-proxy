
```rust
tokio::task::spawn
```

```rust
pub fn spawn<F>(future: F) -> JoinHandle<F::Output>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
```

---

Spawns a new asynchronous task, returning a
[`JoinHandle`](https://docs.rs/tokio/1.54.2/tokio/runtime/task/join/struct.JoinHandle.html) for it.

The provided future will start running in the background immediately
when `spawn` is called, even if you don't await the returned
[`JoinHandle`](https://docs.rs/tokio/1.54.2/tokio/runtime/task/join/struct.JoinHandle.html).

Spawning a task enables the task to execute concurrently to other tasks. The
spawned task may execute on the current thread, or it may be sent to a
different thread to be executed. The specifics depend on the current
[`Runtime`](https://docs.rs/tokio/1.54.2/tokio/runtime/runtime/struct.Runtime.html) configuration. In a
[running runtime](https://docs.rs/tokio/1.54.2/tokio/task/runtime/index.html#driving-the-runtime), the task will start immediately in the
background. On a blocked runtime, the user must drive the runtime forward (for
example, by calling [`Runtime::block_on`](https://docs.rs/tokio/1.54.2/tokio/runtime/runtime/struct.Runtime.html#method.block_on)).
