# Rule: `PA_E030` / `PA_E031` — `@struct` Surgery (No Mixed Lists / Dict / Tuple)

- Homogeneous lists compile to flat contiguous memory; mixed-type rows (`PA_E030`) or `dict`/`set`/`tuple` (`PA_E031`) are rejected.
- **Fix**:
  1. Define a flat `@struct` class with annotated fields only (no methods or inheritance):
     ```python
     @struct
     class Record:
         id: int
         score: float
     ```
  2. Replace mixed lists with `[Record(id=0, score=0.0)] * 0` + `.append(Record(id=..., score=...))`.
  3. Replace tuple returns with a small `@struct` return type.
