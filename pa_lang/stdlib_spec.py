"""Declarative registry of native libpa standard-library runtime primitives.

Each PrimSpec describes a C runtime function in `runtime_stdlib.c` with:
- portable register/pointer C ABI (views pass `(ptr, len)`; view/vec returns use an `out` pointer)
- static mutability metadata (`mut_args`) enforced by `Validator` (PA_E050 / PA_E089)
- static lifetime-borrow metadata (`borrows_arg`) enforced by `infer.py` (PA_E040 / PA_E041)
- on-demand link flag (`needs_net`) so binaries only link socket/dlopen libs when needed
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .types import (
    ARENA_T,
    BOOL,
    BYTES_OWNED,
    BYTES_VIEW,
    CSV_DOC_T,
    F64,
    FS_DIR_T,
    HTTP_RESP_T,
    I64,
    JSON_DOC_T,
    MAP_I64_F64,
    MAP_I64_I64,
    MAP_STR_F64,
    MAP_STR_I64,
    MAP_STR_STR,
    STR_OWNED,
    STR_VIEW,
    TCP_STREAM_T,
    U64,
    U8,
    VOID,
    Span,
    Type,
)

SPAN_U8 = Span(U8)


@dataclass(frozen=True)
class PrimSpec:
    name: str
    c_name: str
    # Each param is (kind, pa_type) where kind in {"val", "view", "mut_view", "mut_vec"}
    params: tuple[tuple[str, Type], ...]
    ret: Type
    mut_args: tuple[int, ...] = ()
    borrows_arg: Optional[int] = None
    preserves_views: bool = False  # True for chained-chunk Arena bumps that never move existing slices
    needs_net: bool = False


_SPECS: tuple[PrimSpec, ...] = (
    # ---- Priority 1: Bytes, String, Arena, Map ----
    PrimSpec("__pa_bytes_new", "pa_bytes_new", (("val", I64),), BYTES_OWNED),
    PrimSpec("__pa_bytes_from_view", "pa_bytes_from_view", (("view", BYTES_VIEW),), BYTES_OWNED),
    PrimSpec("__pa_as_bytes", "pa_as_bytes", (("view", STR_VIEW),), BYTES_VIEW, borrows_arg=0),
    PrimSpec("__pa_utf8_valid", "pa_utf8_valid", (("view", BYTES_VIEW),), BOOL),
    PrimSpec("__pa_from_utf8", "pa_from_utf8", (("view", BYTES_VIEW),), STR_VIEW, borrows_arg=0),
    PrimSpec("__pa_bytes_find", "pa_bytes_find", (("view", BYTES_VIEW), ("view", BYTES_VIEW), ("val", I64)), I64),
    PrimSpec("__pa_bytes_rfind", "pa_bytes_rfind", (("view", BYTES_VIEW), ("view", BYTES_VIEW)), I64),
    PrimSpec("__pa_bytes_cmp", "pa_bytes_cmp", (("view", BYTES_VIEW), ("view", BYTES_VIEW)), I64),
    PrimSpec("__pa_bytes_to_hex", "pa_bytes_to_hex", (("view", BYTES_VIEW),), STR_OWNED),
    PrimSpec("__pa_bytes_from_hex", "pa_bytes_from_hex", (("view", STR_VIEW),), BYTES_OWNED),
    PrimSpec(
        "__pa_bytes_append_view",
        "pa_bytes_append_view",
        (("mut_vec", BYTES_OWNED), ("view", BYTES_VIEW)),
        VOID,
        mut_args=(0,),
    ),
    PrimSpec("__pa_str_trim", "pa_str_trim", (("view", STR_VIEW), ("val", I64)), STR_VIEW, borrows_arg=0),
    PrimSpec("__pa_str_to_lower", "pa_str_to_lower", (("view", STR_VIEW),), STR_OWNED),
    PrimSpec("__pa_str_to_upper", "pa_str_to_upper", (("view", STR_VIEW),), STR_OWNED),
    PrimSpec("__pa_str_replace", "pa_str_replace", (("view", STR_VIEW), ("view", STR_VIEW), ("view", STR_VIEW)), STR_OWNED),
    PrimSpec("__pa_str_parse_i64", "pa_str_parse_i64", (("view", STR_VIEW), ("val", I64), ("val", I64)), I64),
    PrimSpec("__pa_str_parse_f64", "pa_str_parse_f64", (("view", STR_VIEW), ("val", I64), ("val", F64)), F64),
    PrimSpec("__pa_str_from_i64", "pa_str_from_i64", (("val", I64),), STR_OWNED),
    PrimSpec("__pa_str_from_u64", "pa_str_from_u64", (("val", U64),), STR_OWNED),
    PrimSpec("__pa_str_from_f64", "pa_str_from_f64", (("val", F64),), STR_OWNED),
    PrimSpec("__pa_arena_new", "pa_arena_new", (("val", I64),), ARENA_T),
    PrimSpec(
        "__pa_arena_alloc_bytes",
        "pa_arena_alloc_bytes",
        (("val", ARENA_T), ("val", I64)),
        SPAN_U8,
        mut_args=(0,),
        borrows_arg=0,
        preserves_views=True,
    ),
    PrimSpec(
        "__pa_arena_copy_bytes",
        "pa_arena_copy_bytes",
        (("val", ARENA_T), ("view", BYTES_VIEW)),
        BYTES_VIEW,
        mut_args=(0,),
        borrows_arg=0,
        preserves_views=True,
    ),
    PrimSpec(
        "__pa_arena_copy_str",
        "pa_arena_copy_str",
        (("val", ARENA_T), ("view", STR_VIEW)),
        STR_VIEW,
        mut_args=(0,),
        borrows_arg=0,
        preserves_views=True,
    ),
    PrimSpec("__pa_arena_used", "pa_arena_used", (("val", ARENA_T),), I64),
    PrimSpec("__pa_arena_capacity", "pa_arena_capacity", (("val", ARENA_T),), I64),
    PrimSpec("__pa_arena_reset", "pa_arena_reset", (("val", ARENA_T),), VOID, mut_args=(0,)),
    PrimSpec("__pa_map_str_i64", "pa_map_new_str_i64", (), MAP_STR_I64),
    PrimSpec("__pa_map_str_f64", "pa_map_new_str_f64", (), MAP_STR_F64),
    PrimSpec("__pa_map_str_str", "pa_map_new_str_str", (), MAP_STR_STR),
    PrimSpec("__pa_map_i64_i64", "pa_map_new_i64_i64", (), MAP_I64_I64),
    PrimSpec("__pa_map_i64_f64", "pa_map_new_i64_f64", (), MAP_I64_F64),
    # ---- Priority 2: Zero-Copy JSON, CSV, Permission-Controlled I/O, Env, CLI ----
    PrimSpec("__pa_json_parse", "pa_json_parse", (("view", STR_VIEW),), JSON_DOC_T, borrows_arg=0),
    PrimSpec("__pa_json_ok", "pa_json_ok", (("val", JSON_DOC_T),), BOOL),
    PrimSpec("__pa_json_error", "pa_json_error", (("val", JSON_DOC_T),), STR_VIEW, borrows_arg=0),
    PrimSpec("__pa_json_root", "pa_json_root", (("val", JSON_DOC_T),), I64),
    PrimSpec("__pa_json_type", "pa_json_type", (("val", JSON_DOC_T), ("val", I64)), I64),
    PrimSpec("__pa_json_len", "pa_json_len", (("val", JSON_DOC_T), ("val", I64)), I64),
    PrimSpec("__pa_json_get", "pa_json_get", (("val", JSON_DOC_T), ("val", I64), ("view", STR_VIEW)), I64),
    PrimSpec("__pa_json_at", "pa_json_at", (("val", JSON_DOC_T), ("val", I64), ("val", I64)), I64),
    PrimSpec("__pa_json_key_at", "pa_json_key_at", (("val", JSON_DOC_T), ("val", I64), ("val", I64)), STR_VIEW, borrows_arg=0),
    PrimSpec("__pa_json_val_at", "pa_json_val_at", (("val", JSON_DOC_T), ("val", I64), ("val", I64)), I64),
    PrimSpec("__pa_json_str", "pa_json_str", (("val", JSON_DOC_T), ("val", I64)), STR_VIEW, borrows_arg=0),
    PrimSpec("__pa_json_unescape", "pa_json_unescape", (("val", JSON_DOC_T), ("val", I64)), STR_OWNED),
    PrimSpec("__pa_json_i64", "pa_json_i64", (("val", JSON_DOC_T), ("val", I64)), I64),
    PrimSpec("__pa_json_f64", "pa_json_f64", (("val", JSON_DOC_T), ("val", I64)), F64),
    PrimSpec("__pa_json_bool", "pa_json_bool", (("val", JSON_DOC_T), ("val", I64)), BOOL),
    PrimSpec("__pa_json_escape", "pa_json_escape", (("view", STR_VIEW),), STR_OWNED),
    PrimSpec("__pa_csv_parse", "pa_csv_parse", (("view", STR_VIEW), ("val", I64)), CSV_DOC_T, borrows_arg=0),
    PrimSpec("__pa_csv_rows", "pa_csv_rows", (("val", CSV_DOC_T),), I64),
    PrimSpec("__pa_csv_cols", "pa_csv_cols", (("val", CSV_DOC_T), ("val", I64)), I64),
    PrimSpec("__pa_csv_field", "pa_csv_field", (("val", CSV_DOC_T), ("val", I64), ("val", I64)), STR_VIEW, borrows_arg=0),
    PrimSpec("__pa_csv_field_unescape", "pa_csv_field_unescape", (("val", CSV_DOC_T), ("val", I64), ("val", I64)), STR_OWNED),
    PrimSpec("__pa_csv_field_i64", "pa_csv_field_i64", (("val", CSV_DOC_T), ("val", I64), ("val", I64)), I64),
    PrimSpec("__pa_csv_field_f64", "pa_csv_field_f64", (("val", CSV_DOC_T), ("val", I64), ("val", I64)), F64),
    PrimSpec("__pa_io_enable_sandbox", "pa_io_enable_sandbox", (), VOID),
    PrimSpec("__pa_io_allow_read", "pa_io_allow_read", (("view", STR_VIEW),), I64),
    PrimSpec("__pa_io_allow_write", "pa_io_allow_write", (("view", STR_VIEW),), I64),
    PrimSpec("__pa_io_allow_env", "pa_io_allow_env", (("view", STR_VIEW),), I64),
    PrimSpec("__pa_io_allow_net", "pa_io_allow_net", (("view", STR_VIEW),), I64),
    PrimSpec("__pa_io_lock_policy", "pa_io_lock_policy", (), VOID),
    PrimSpec("__pa_io_last_error", "pa_io_last_error", (), I64),
    PrimSpec("__pa_io_last_error_msg", "pa_io_last_error_msg", (), STR_VIEW),
    PrimSpec("__pa_fs_read_bytes", "pa_fs_read_bytes", (("view", STR_VIEW),), BYTES_OWNED),
    PrimSpec("__pa_fs_read_text", "pa_fs_read_text", (("view", STR_VIEW),), STR_OWNED),
    PrimSpec("__pa_fs_write_bytes", "pa_fs_write_bytes", (("view", STR_VIEW), ("view", BYTES_VIEW)), I64),
    PrimSpec("__pa_fs_append_bytes", "pa_fs_append_bytes", (("view", STR_VIEW), ("view", BYTES_VIEW)), I64),
    PrimSpec("__pa_fs_exists", "pa_fs_exists", (("view", STR_VIEW),), BOOL),
    PrimSpec("__pa_fs_file_size", "pa_fs_file_size", (("view", STR_VIEW),), I64),
    PrimSpec("__pa_fs_remove", "pa_fs_remove", (("view", STR_VIEW),), I64),
    PrimSpec("__pa_fs_mkdir", "pa_fs_mkdir", (("view", STR_VIEW),), I64),
    PrimSpec("__pa_fs_open_dir", "pa_fs_open_dir", (("view", STR_VIEW), ("val", BOOL)), FS_DIR_T),
    PrimSpec("__pa_fs_dir_ok", "pa_fs_dir_ok", (("val", FS_DIR_T),), BOOL),
    PrimSpec("__pa_fs_dir_read_bytes", "pa_fs_dir_read_bytes", (("val", FS_DIR_T), ("view", STR_VIEW)), BYTES_OWNED),
    PrimSpec("__pa_fs_dir_read_text", "pa_fs_dir_read_text", (("val", FS_DIR_T), ("view", STR_VIEW)), STR_OWNED),
    PrimSpec(
        "__pa_fs_dir_write_bytes",
        "pa_fs_dir_write_bytes",
        (("val", FS_DIR_T), ("view", STR_VIEW), ("view", BYTES_VIEW)),
        I64,
    ),
    PrimSpec("__pa_stdin_read_line", "pa_stdin_read_line", (), STR_OWNED),
    PrimSpec("__pa_stdin_read_all", "pa_stdin_read_all", (), STR_OWNED),
    PrimSpec("__pa_io_write_stderr", "pa_io_write_stderr", (("view", STR_VIEW),), I64),
    PrimSpec("__pa_env_get", "pa_env_get", (("view", STR_VIEW),), STR_OWNED),
    PrimSpec("__pa_env_has", "pa_env_has", (("view", STR_VIEW),), BOOL),
    PrimSpec("__pa_env_set", "pa_env_set", (("view", STR_VIEW), ("view", STR_VIEW)), I64),
    PrimSpec("__pa_cli_argc", "pa_cli_argc", (), I64),
    PrimSpec("__pa_cli_arg", "pa_cli_arg", (("val", I64),), STR_VIEW),
    # ---- Priority 3: RNG, SHA-256 / BLAKE3, Nanosecond Timers ----
    PrimSpec("__pa_rand_seed", "pa_rand_seed", (("val", U64),), VOID),
    PrimSpec("__pa_rand_u64", "pa_rand_u64", (), U64),
    PrimSpec("__pa_rand_f64", "pa_rand_f64", (), F64),
    PrimSpec("__pa_rand_normal", "pa_rand_normal", (("val", F64), ("val", F64)), F64),
    PrimSpec("__pa_csprng_u64", "pa_csprng_u64", (), U64),
    PrimSpec("__pa_csprng_bytes", "pa_csprng_bytes", (("mut_view", SPAN_U8),), I64, mut_args=(0,)),
    PrimSpec("__pa_sha256", "pa_sha256", (("view", BYTES_VIEW),), BYTES_OWNED),
    PrimSpec("__pa_sha256_hex", "pa_sha256_hex", (("view", BYTES_VIEW),), STR_OWNED),
    PrimSpec("__pa_hmac_sha256_hex", "pa_hmac_sha256_hex", (("view", BYTES_VIEW), ("view", BYTES_VIEW)), STR_OWNED),
    PrimSpec("__pa_blake3", "pa_blake3", (("view", BYTES_VIEW),), BYTES_OWNED),
    PrimSpec("__pa_blake3_hex", "pa_blake3_hex", (("view", BYTES_VIEW),), STR_OWNED),
    PrimSpec("__pa_blake3_keyed_hex", "pa_blake3_keyed_hex", (("view", BYTES_VIEW), ("view", BYTES_VIEW)), STR_OWNED),
    PrimSpec("__pa_time_now_ns", "pa_time_now_ns", (), I64),
    PrimSpec("__pa_time_unix_ns", "pa_time_unix_ns", (), I64),
    PrimSpec("__pa_time_sleep_ns", "pa_time_sleep_ns", (("val", I64),), VOID),
    # ---- Priority 4: Secure HTTP & TCP Socket Client ----
    PrimSpec(
        "__pa_tcp_connect",
        "pa_tcp_connect",
        (("view", STR_VIEW), ("val", I64), ("val", I64)),
        TCP_STREAM_T,
        needs_net=True,
    ),
    PrimSpec("__pa_tcp_ok", "pa_tcp_ok", (("val", TCP_STREAM_T),), BOOL, needs_net=True),
    PrimSpec("__pa_tcp_error", "pa_tcp_error", (("val", TCP_STREAM_T),), STR_VIEW, borrows_arg=0, needs_net=True),
    PrimSpec(
        "__pa_tcp_write",
        "pa_tcp_write",
        (("val", TCP_STREAM_T), ("view", BYTES_VIEW)),
        I64,
        mut_args=(0,),
        needs_net=True,
    ),
    PrimSpec(
        "__pa_tcp_read",
        "pa_tcp_read",
        (("val", TCP_STREAM_T), ("val", I64)),
        BYTES_OWNED,
        mut_args=(0,),
        needs_net=True,
    ),
    PrimSpec("__pa_tcp_close", "pa_tcp_close", (("val", TCP_STREAM_T),), VOID, mut_args=(0,), needs_net=True),
    PrimSpec(
        "__pa_http_request",
        "pa_http_request",
        (
            ("view", STR_VIEW),
            ("view", STR_VIEW),
            ("view", STR_VIEW),
            ("view", BYTES_VIEW),
            ("val", I64),
            ("val", I64),
        ),
        HTTP_RESP_T,
        needs_net=True,
    ),
    PrimSpec("__pa_http_status", "pa_http_status", (("val", HTTP_RESP_T),), I64, needs_net=True),
    PrimSpec("__pa_http_ok", "pa_http_ok", (("val", HTTP_RESP_T),), BOOL, needs_net=True),
    PrimSpec("__pa_http_body", "pa_http_body", (("val", HTTP_RESP_T),), BYTES_VIEW, borrows_arg=0, needs_net=True),
    PrimSpec("__pa_http_text", "pa_http_text", (("val", HTTP_RESP_T),), STR_VIEW, borrows_arg=0, needs_net=True),
    PrimSpec(
        "__pa_http_header",
        "pa_http_header",
        (("val", HTTP_RESP_T), ("view", STR_VIEW)),
        STR_VIEW,
        borrows_arg=0,
        needs_net=True,
    ),
    PrimSpec("__pa_http_error", "pa_http_error", (("val", HTTP_RESP_T),), STR_VIEW, borrows_arg=0, needs_net=True),
)

STDLIB_PRIMITIVES: dict[str, PrimSpec] = {s.name: s for s in _SPECS}
