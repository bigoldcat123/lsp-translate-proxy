
```rust
core::intrinsics
```

```rust
pub const unsafe fn transmute<Src, Dst>(src: Src) -> Dst
```

---

Reinterprets the bits of a value of one type as another type.

Both types must have the same size. Compilation will fail if this is not guaranteed.

`transmute` is semantically equivalent to a bitwise move of one type
into another. It copies the bits from the source value into the
destination value, then forgets the original. Note that source and destination
are passed by-value, which means if `Src` or `Dst` contain padding, that padding
is *not* guaranteed to be preserved by `transmute`.
