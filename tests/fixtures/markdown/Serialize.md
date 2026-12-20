
```rust
serde_core::ser
```

```rust
pub trait Serialize
```

---

A **data structure** that can be serialized into any data format supported
by Serde.

Serde provides `Serialize` implementations for many Rust primitive and
standard library types. The complete list is [here](https://docs.rs/serde_core/1.0.230/serde_core/ser/index.html). All of
these can be serialized using Serde out of the box.
