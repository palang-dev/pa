# Cython Fast Cheatsheet (Static Prefix)

## Workflow (No Overthinking)
Draft flat, idiomatic Cython directly on pass 1—do NOT over-analyze edge cases before compiling. On repairs, emit ONLY minimal SEARCH/REPLACE patches (no full rewrites).

## setup.py (Pre-installed Cython + NumPy)
```python
from setuptools import Extension, setup
from Cython.Build import cythonize

ext = Extension(
    "kernel_cy",
    ["kernel.pyx"],
    extra_compile_args=["-O3"],
    libraries=["m"],
)
setup(ext_modules=cythonize([ext], language_level=3))
```

## Zero-Copy Typed Memoryview & C-Speed Rules
- Always add file-top compiler directives:
  `# cython: boundscheck=False, wraparound=False, cdivision=True, initializedcheck=False`
- Accept Python `bytes` as `const unsigned char[::1]` (or `const uint8_t[::1]`).
- Accept NumPy/memoryview arrays via contiguous typed memoryviews (`const double[::1]`, `double[::1]`, `const int64_t[::1]`, `int64_t[::1]`, `uint8_t[::1]`).
- Use `from libc.stdint cimport uint8_t, uint32_t, int32_t, int64_t`, `from libc.math cimport sin, cos, sqrt, floor, ceil, fabs`, `from libc.stdlib cimport malloc, free`, `from libc.string cimport memcpy, memset`.
- Performance: put hot loops inside `cdef ... nogil:` helpers with C types (`Py_ssize_t`, `double`, `int64_t`, `cdef struct`); avoid Python objects, lists, or tuple indexing inside inner loops; pre-allocate C scratch buffers via `malloc`/`free` (with `try ... finally: free(buf)`) outside hot loops; watch C `%` on negative integers (`((a % m) + m) % m` when Python modulo is needed).
