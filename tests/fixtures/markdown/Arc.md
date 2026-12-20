
```rust
alloc::sync
```

```rust
pub struct Arc<T, A = Global>
where
    T: ?Sized,
    A: Allocator,
{ /* … */ }
```

---

A thread-safe reference-counting pointer. 'Arc' stands for 'Atomically
Reference Counted'.

The type `Arc<T>` provides shared ownership of a value of type `T`,
allocated in the heap. Invoking [`clone`](https://doc.rust-lang.org/nightly/core/clone/trait.Clone.html#tymethod.clone) on `Arc` produces
a new `Arc` instance, which points to the same allocation on the heap as the
source `Arc`, while increasing a reference count. When the last `Arc`
pointer to a given allocation is destroyed, the value stored in that allocation (often
referred to as "inner value") is also dropped.
