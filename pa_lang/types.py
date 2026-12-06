"""Continuous-memory type system and Compiler Intrinsics registry."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

STACK_LIMIT = 64 * 1024          # Level-1 stack ceiling
COPY_WARN_LIMIT = 4 * 1024       # PA_W001 threshold for one value-copy


class Type:
    """Base class. size/align are in bytes, following the C++ layout."""
    def fmt(self) -> str:
        raise NotImplementedError

    def __str__(self) -> str:
        return self.fmt()


@dataclass(frozen=True)
class Scalar(Type):
    name: str
    size: int
    kind: str  # "int" | "float" | "bool" | "void"

    @property
    def align(self) -> int:  # type: ignore[override]
        return max(self.size, 1)

    def fmt(self) -> str:
        return self.name


I32 = Scalar("i32", 4, "int")
I64 = Scalar("i64", 8, "int")
U8 = Scalar("u8", 1, "int")
U32 = Scalar("u32", 4, "int")
U64 = Scalar("u64", 8, "int")
F32 = Scalar("f32", 4, "float")
F64 = Scalar("f64", 8, "float")
BOOL = Scalar("bool", 1, "bool")
VOID = Scalar("void", 0, "void")


@dataclass(frozen=True)
class ViewT(Type):
    """str_view / bytes_view: {u8*, i64}."""
    name: str
    size: int = 16
    align: int = 8

    def fmt(self) -> str:
        return self.name


STR_VIEW = ViewT("str_view")
BYTES_VIEW = ViewT("bytes_view")


@dataclass(frozen=True)
class UnknownT(Type):
    size = 0
    align = 1

    def fmt(self) -> str:
        return "unknown"


UNKNOWN = UnknownT()


@dataclass(frozen=True)
class FixedList(Type):
    elem: Type
    n: int

    @property
    def size(self) -> int:  # type: ignore[override]
        return self.elem.size * self.n

    @property
    def align(self) -> int:  # type: ignore[override]
        return self.elem.align

    def fmt(self) -> str:
        return f"list[{self.elem.fmt()}, {self.n}]"


@dataclass(frozen=True)
class StackVec(Type):
    elem: Type
    max_n: int

    @property
    def size(self) -> int:  # type: ignore[override]
        return self.elem.size * self.max_n + 8

    @property
    def align(self) -> int:  # type: ignore[override]
        return max(self.elem.align, 8)

    def fmt(self) -> str:
        return f"StackVec<{self.elem.fmt()}, max={self.max_n}>"


@dataclass(frozen=True)
class Vec(Type):
    elem: Type
    align: int = 8

    @property
    def size(self) -> int:  # type: ignore[override]
        return 48 if isinstance(resolve(self.elem), Vec) else 24

    def fmt(self) -> str:
        return f"Vec<{self.elem.fmt()}>"


def is_csr(t: Type) -> bool:
    """Return True if t is a 1-level ragged nested list Vec<Vec<T>> lowered to flat CSR."""
    rt = resolve(t)
    return isinstance(rt, Vec) and isinstance(resolve(rt.elem), Vec)


@dataclass(frozen=True)
class StrOwned(Vec):
    """Owned heap string produced by concatenation: {u8*, len, cap}, RAII like Vec<u8>."""
    elem: Type = U8

    def fmt(self) -> str:
        return "String"


@dataclass(frozen=True)
class BytesOwned(Vec):
    """Owned mutable heap byte buffer: {u8*, len, cap}, RAII like Vec<u8>."""
    elem: Type = U8

    def fmt(self) -> str:
        return "Bytes"


STR_OWNED = StrOwned()
BYTES_OWNED = BytesOwned()


def is_str(t: Type) -> bool:
    return t == STR_VIEW or isinstance(t, StrOwned)


def is_bytes(t: Type) -> bool:
    rt = resolve(t)
    if rt == BYTES_VIEW or isinstance(rt, BytesOwned):
        return True
    if isinstance(rt, (Vec, StackVec, FixedList, Span)) and not isinstance(rt, StrOwned):
        return resolve(rt.elem) == U8
    return False


def is_byte_like(t: Type) -> bool:
    """True for str_view, String, bytes_view, Bytes, span[u8], Vec[u8], StackVec[u8], list[u8, N]."""
    return is_str(t) or is_bytes(t)


@dataclass(frozen=True)
class HandleT(Type):
    """RAII-managed opaque native resource handle (8-byte pointer with deterministic destructor)."""
    name: str
    dtor: str
    size: int = 8
    align: int = 8
    reallocatable: bool = False

    def fmt(self) -> str:
        return self.name


@dataclass(frozen=True)
class MapT(HandleT):
    """Typed RAII hash map handle."""
    key: Type = STR_VIEW
    val: Type = I64
    name: str = "Map"
    dtor: str = "pa_map_free"
    reallocatable: bool = True

    def fmt(self) -> str:
        k = "str_view" if self.key == STR_VIEW else self.key.fmt()
        v = "String" if isinstance(self.val, StrOwned) else self.val.fmt()
        return f"Map[{k}, {v}]"


ARENA_T = HandleT("Arena", "pa_arena_free", reallocatable=True)
JSON_DOC_T = HandleT("JsonDoc", "pa_json_free", reallocatable=False)
CSV_DOC_T = HandleT("CsvDoc", "pa_csv_free", reallocatable=False)
FS_DIR_T = HandleT("FsDir", "pa_fs_dir_free", reallocatable=False)
FILE_T = HandleT("File", "pa_file_free", reallocatable=False)
DIR_LIST_T = HandleT("DirList", "pa_dir_list_free", reallocatable=False)
STR_BUF_T = HandleT("StrBuf", "pa_sb_free", reallocatable=True)
JSON_WRITER_T = HandleT("JsonWriter", "pa_jw_free", reallocatable=True)
CSV_WRITER_T = HandleT("CsvWriter", "pa_cw_free", reallocatable=True)
HTTP_RESP_T = HandleT("HttpResponse", "pa_http_resp_free", reallocatable=False)
TCP_STREAM_T = HandleT("TcpStream", "pa_tcp_free", reallocatable=False)
PROC_CMD_T = HandleT("ProcCmd", "pa_proc_cmd_free", reallocatable=True)
PROC_RES_T = HandleT("ProcResult", "pa_proc_res_free", reallocatable=False)

MAP_STR_I64 = MapT(key=STR_VIEW, val=I64)
MAP_STR_F64 = MapT(key=STR_VIEW, val=F64)
MAP_STR_STR = MapT(key=STR_VIEW, val=STR_OWNED)
MAP_I64_I64 = MapT(key=I64, val=I64)
MAP_I64_F64 = MapT(key=I64, val=F64)


@dataclass(frozen=True)
class Ptr(Type):
    elem: Type
    size: int = 8
    align: int = 8

    def fmt(self) -> str:
        return f"ptr[{self.elem.fmt()}]"


@dataclass(frozen=True)
class Span(Type):
    elem: Type
    size: int = 16
    align: int = 8

    def fmt(self) -> str:
        return f"span[{self.elem.fmt()}]"


@dataclass(frozen=True)
class StructT(Type):
    name: str
    fields: tuple = ()  # tuple[(field_name, Type), ...]

    @property
    def align(self) -> int:  # type: ignore[override]
        return max((t.align for _, t in self.fields), default=1)

    @property
    def size(self) -> int:  # type: ignore[override]
        off = 0
        for _, t in self.fields:
            off = _round_up(off, t.align) + t.size
        return _round_up(off, self.align)

    def field_type(self, fname: str) -> Optional[Type]:
        for n, t in self.fields:
            if n == fname:
                return t
        return None

    def fmt(self) -> str:
        return self.name


@dataclass
class DynList(Type):
    """Inference-time list whose storage class is decided by escape analysis."""
    elem: Optional[Type] = None
    final: Optional[Type] = None
    line: int = 0

    @property
    def size(self) -> int:  # type: ignore[override]
        return self.final.size if self.final else 0

    def fmt(self) -> str:
        if self.final:
            return self.final.fmt()
        return f"list[{self.elem.fmt() if self.elem else '?'}]"


def _round_up(x: int, a: int) -> int:
    return (x + a - 1) // a * a


_PY_NAMES = {
    "i64": "int",
    "u64": "uint",
    "f64": "float",
    "i32": "int32",
    "u8": "uint8",
    "u32": "uint32",
    "f32": "float32",
}


def display(t: Type) -> str:
    """Python-flavoured spelling: defaults show as int/float; narrow widths (i32 u8 f32) keep their real name."""
    t = resolve(t)
    if isinstance(t, Scalar):
        return _PY_NAMES.get(t.name, t.name)
    if isinstance(t, StrOwned):
        return "String"
    if isinstance(t, BytesOwned):
        return "Bytes"
    if isinstance(t, MapT):
        k = "str_view" if t.key == STR_VIEW else display(t.key)
        v = "String" if isinstance(t.val, StrOwned) else display(t.val)
        return f"Map[{k}, {v}]"
    if isinstance(t, HandleT):
        return t.name
    if isinstance(t, FixedList):
        return f"list[{display(t.elem)}, {t.n}]"
    if isinstance(t, StackVec):
        return f"StackVec<{display(t.elem)}, max={t.max_n}>"
    if isinstance(t, Vec):
        return f"Vec<{display(t.elem)}>"
    if isinstance(t, (Ptr, Span)):
        return f"{'ptr' if isinstance(t, Ptr) else 'span'}[{display(t.elem)}]"
    return t.fmt()


def simple_display(t: Type) -> str:
    """Lowest-cognitive-load spelling for default inlay hints: Python names, no sizes / storage classes."""
    t = resolve(t)
    if isinstance(t, (StrOwned, ViewT)) and t.fmt() in ("String", "str_view"):
        return "str"
    if isinstance(t, BytesOwned) or t == BYTES_VIEW:
        return "bytes"
    if isinstance(t, MapT):
        return display(t)
    if isinstance(t, HandleT):
        return t.name
    if isinstance(t, (FixedList, Vec, StackVec)):
        return f"list[{simple_display(t.elem)}]"
    if isinstance(t, (Ptr, Span)):
        return f"{'ptr' if isinstance(t, Ptr) else 'span'}[{simple_display(t.elem)}]"
    return display(t)


def resolve(t: Type) -> Type:
    """Collapse DynList placeholders to their final storage type."""
    if isinstance(t, DynList):
        return t.final if t.final else Vec(t.elem or UNKNOWN)
    return t


SCALARS = {t.name: t for t in (I32, I64, U8, U32, U64, F32, F64, BOOL, VOID)}
SCALARS["str_view"] = STR_VIEW
SCALARS["bytes_view"] = BYTES_VIEW
SCALARS["String"] = STR_OWNED
SCALARS["Bytes"] = BYTES_OWNED
SCALARS["Arena"] = ARENA_T
SCALARS["JsonDoc"] = JSON_DOC_T
SCALARS["CsvDoc"] = CSV_DOC_T
SCALARS["FsDir"] = FS_DIR_T
SCALARS["File"] = FILE_T
SCALARS["DirList"] = DIR_LIST_T
SCALARS["StrBuf"] = STR_BUF_T
SCALARS["JsonWriter"] = JSON_WRITER_T
SCALARS["CsvWriter"] = CSV_WRITER_T
SCALARS["HttpResponse"] = HTTP_RESP_T
SCALARS["TcpStream"] = TCP_STREAM_T
SCALARS["ProcCmd"] = PROC_CMD_T
SCALARS["ProcResult"] = PROC_RES_T
SCALARS["int"] = I64          # Python/NumPy-flavoured defaults and explicit widths
SCALARS["uint"] = U64
SCALARS["float"] = F64
SCALARS["int32"] = I32
SCALARS["int64"] = I64
SCALARS["uint8"] = U8
SCALARS["uint32"] = U32
SCALARS["uint64"] = U64
SCALARS["float32"] = F32
SCALARS["float64"] = F64

AGGREGATES = (FixedList, StackVec, Vec, StructT)
ABI_SCALARS = (I32, I64, U8, U32, U64, F32, F64, BOOL)


def is_aggregate(t: Type) -> bool:
    return isinstance(resolve(t), AGGREGATES)


def is_scalar_struct(t: Type) -> bool:
    """True when `t` is a non-empty @struct whose fields are all C-ABI scalars."""
    rt = resolve(t)
    return (
        isinstance(rt, StructT)
        and len(rt.fields) > 0
        and all(resolve(ft) in ABI_SCALARS for _, ft in rt.fields)
    )


def has_view_field(t: Type) -> bool:
    """True when `t` is a @struct containing any borrowed view field (span / str_view / bytes_view), recursively."""
    rt = resolve(t)
    if not isinstance(rt, StructT):
        return False
    for _, ft in rt.fields:
        rft = resolve(ft)
        if isinstance(rft, Span) or rft in (STR_VIEW, BYTES_VIEW) or has_view_field(rft):
            return True
    return False


def has_owned_field(t: Type) -> bool:
    """True when `t` is a @struct containing any RAII-owned field (Vec / String / Bytes / HandleT), recursively."""
    rt = resolve(t)
    if not isinstance(rt, StructT):
        return False
    for _, ft in rt.fields:
        rft = resolve(ft)
        if isinstance(rft, (Vec, HandleT)) or has_owned_field(rft):
            return True
    return False


def is_numeric(t: Type) -> bool:
    return isinstance(t, Scalar) and t.kind in ("int", "float")


def promote(a: Type, b: Type) -> Type:
    """Numeric promotion for binary arithmetic."""
    if not (isinstance(a, Scalar) and isinstance(b, Scalar)):
        return UNKNOWN
    if a.kind == "void" or b.kind == "void":
        return UNKNOWN
    if F64 in (a, b):
        return F64
    if F32 in (a, b):
        return F32
    if U64 in (a, b):
        return U64
    if I64 in (a, b):
        return I64
    if U32 in (a, b):
        return U32
    return I32


# ---------------------------------------------------------------------------
# Compiler Intrinsics registry
# ---------------------------------------------------------------------------
INTRINSICS = {
    "mut": "mut(x) -> explicit mutable borrow",
    "span": "span(arr, start, len) -> zero-copy view",
    "copy": "copy(dst, src, count) -> checked memmove",
    "zeroize": "zeroize(mut(buf)) -> securely wipe memory (non-elidable)",
    "ct_eq": "ct_eq(a, b) -> constant-time byte equality (bool)",
    "dot": "dot(a, b) -> SIMD-vectorized float dot product (f32/f64 spans or lists)",
    "l2_sq": "l2_sq(a, b) -> SIMD-vectorized squared L2 distance (f32/f64 spans or lists)",
    "parallel": "parallel([start,] stop) -> data-parallel range across pthread pool",
    "alloc": "alloc(T, n) -> ptr[T] (requires --allow-unsafe)",
    "free": "free(p) (requires --allow-unsafe)",
}
MATH_UNARY = (
    "sin", "cos", "tan", "asin", "acos", "atan",
    "sinh", "cosh", "tanh",
    "sqrt", "cbrt", "exp", "expm1", "log", "log2", "log10", "log1p",
    "floor", "ceil", "round", "trunc",
)
MATH_BINARY = ("atan2", "pow", "hypot", "copysign")
MATH_TERNARY = ("fma",)
MATH_PRED = ("isnan", "isinf", "isfinite")
LLVM_MATH_INTRINSICS = {
    "sin": "llvm.sin.f64",
    "cos": "llvm.cos.f64",
    "sqrt": "llvm.sqrt.f64",
    "exp": "llvm.exp.f64",
    "log": "llvm.log.f64",
    "log2": "llvm.log2.f64",
    "log10": "llvm.log10.f64",
    "floor": "llvm.floor.f64",
    "ceil": "llvm.ceil.f64",
    "round": "llvm.round.f64",
    "trunc": "llvm.trunc.f64",
    "pow": "llvm.pow.f64",
    "copysign": "llvm.copysign.f64",
    "fma": "llvm.fma.f64",
}
BUILTINS_OK = {
    "range", "len", "min", "max", "abs", "print", "bool",
    "int", "uint", "float",
    "int32", "int64", "uint8", "uint32", "uint64", "float32", "float64",
    "i32", "i64", "u8", "u32", "u64", "f32", "f64",
    *MATH_UNARY, *MATH_BINARY, *MATH_TERNARY, *MATH_PRED,
}
FORBIDDEN_CALLS = {
    "eval", "exec", "compile", "getattr", "setattr", "hasattr", "delattr",
    "globals", "locals", "vars", "type", "__import__", "isinstance",
}
LIST_MUTATORS = {"append", "extend", "insert", "pop", "remove", "clear", "sort", "reverse", "reserve", "set", "delete"}
ALLOWED_IMPORT_ROOTS = {"pa", "pa_lang"}  # plus project-local .paw and stdlib .pa modules


def parse_annotation(node, structs: dict) -> Type:
    """Translate a Python annotation AST node into a Pa Type."""
    import ast
    if node is None:
        return UNKNOWN
    if isinstance(node, ast.Constant) and node.value is None:
        return VOID
    if isinstance(node, ast.Name):
        if node.id in SCALARS:
            return SCALARS[node.id]
        return structs.get(node.id, UNKNOWN)
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        head = node.value.id
        sl = node.slice
        args = list(sl.elts) if isinstance(sl, ast.Tuple) else [sl]
        if head == "Map" and len(args) == 2:
            kt = STR_VIEW if (isinstance(args[0], ast.Name) and args[0].id in ("str", "str_view", "String")) else parse_annotation(args[0], structs)
            vt = STR_OWNED if (isinstance(args[1], ast.Name) and args[1].id in ("str", "str_view", "String")) else parse_annotation(args[1], structs)
            if kt in (STR_VIEW, I64) and vt in (I64, F64, STR_OWNED):
                return MapT(key=kt, val=vt)
            return UNKNOWN
        elem = parse_annotation(args[0], structs)
        if head == "list" and len(args) == 2 and isinstance(args[1], ast.Constant):
            return FixedList(elem, int(args[1].value))
        if head == "list" and len(args) == 1:
            return Vec(elem)
        if head in ("Vec", "ptr", "span"):
            return {"Vec": Vec, "ptr": Ptr, "span": Span}[head](elem)
    return UNKNOWN
