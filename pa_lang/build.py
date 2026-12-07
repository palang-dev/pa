"""Compile .pa -> native executable / shared library across Linux, macOS, and Windows."""
from __future__ import annotations

import ast
import glob
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from typing import Optional

from .codegen import CodegenError, generate, generate_with_meta
from .diagnostics import DiagnosticSink
from .infer import analyze
from .toolchain import BundledToolchain, compile_ir_with_clang, find_bundled_toolchain, find_system_clang
from .validator import check_source, default_search_dirs

BRIDGE_C = os.path.join(os.path.dirname(__file__), "runtime_bridge.c")
CORE_C = os.path.join(os.path.dirname(__file__), "runtime_core.c")
STDLIB_C = os.path.join(os.path.dirname(__file__), "runtime_stdlib.c")
SUPPORTED_PLATFORMS = ("linux", "darwin", "win32")


class BuildError(Exception):
    pass


def find_c_compiler() -> tuple[str, str]:
    """Find an available C compiler driver and return (kind, path).

    kind is one of 'bundled-clang', 'msvc', 'clang', 'gcc', 'mingw'. Honours PA_CC if set.
    """
    override = os.environ.get("PA_CC")
    if override:
        resolved = shutil.which(override) or (override if os.path.isfile(override) else "")
        if not resolved:
            raise BuildError(f"PA_CC compiler '{override}' not found")
        base = os.path.basename(resolved).lower()
        if sys.platform == "win32" and base in ("cl", "cl.exe"):
            return "msvc", resolved
        if "clang" in base:
            return "clang", resolved
        return ("mingw" if sys.platform == "win32" else "gcc"), resolved

    tc = find_bundled_toolchain()
    if tc is not None:
        return "bundled-clang", tc.clang_argv[0]

    if sys.platform == "win32":
        # Prefer MSVC (`cl`) in Developer Prompt/CI; otherwise prefer MinGW `gcc` (ships its own CRT/math.h)
        # over bare `clang` (which requires Visual Studio SDK headers in INCLUDE).
        candidates = (("msvc", "cl"), ("mingw", "gcc"), ("clang", "clang"))
    elif sys.platform == "darwin":
        candidates = (("clang", "clang"), ("clang", "cc"), ("gcc", "gcc"))
    else:
        candidates = (("gcc", "gcc"), ("clang", "clang"), ("gcc", "cc"))

    for kind, cmd in candidates:
        hit = shutil.which(cmd)
        if hit:
            return kind, hit

    hints = {
        "win32": "open a Visual Studio Developer Prompt (`cl`) or install LLVM (`clang`) / MinGW (`gcc`)",
        "darwin": "install Xcode Command Line Tools (`xcode-select --install`)",
    }.get(sys.platform, "install a C compiler (e.g. `apt install build-essential`)")
    raise BuildError(f"no C compiler found ({hints})")


def _machine(llvm_mod, compiler_kind: str = ""):
    llvm_mod.initialize_native_target()
    llvm_mod.initialize_native_asmprinter()
    if sys.platform == "win32" and compiler_kind == "mingw":
        target = llvm_mod.Target.from_triple("x86_64-w64-windows-gnu")
    else:
        target = llvm_mod.Target.from_default_triple()
    reloc = "default" if sys.platform == "win32" else "pic"
    return target.create_target_machine(opt=2, reloc=reloc, codemodel="default")


def _ir_to_object_llvmlite(ir_text: str, compiler_kind: str = "") -> bytes:
    from llvmlite import binding as llvm
    tm = _machine(llvm, compiler_kind)
    mod = llvm.parse_assembly(ir_text)
    mod.triple = tm.triple
    mod.data_layout = str(tm.target_data)
    mod.verify()
    try:
        pb = llvm.create_pass_builder(tm, llvm.create_pipeline_tuning_options(speed_level=2))
        pb.getModulePassManager().run(mod, pb)
    except Exception:  # optimizer API differences must never block a build
        pass
    return tm.emit_object(mod)


def ir_to_object(ir_text: str, compiler_kind: str = "") -> bytes:
    """Compile LLVM IR text to a native object file via bundled trimmed LLVM/Clang, llvmlite, or system clang."""
    backend = os.environ.get("PA_LLVM_BACKEND", "auto").strip().lower()
    tc = find_bundled_toolchain()

    if backend == "clang" or (backend == "auto" and tc is not None):
        if tc is not None:
            try:
                return compile_ir_with_clang(
                    ir_text, tc.clang_argv, compiler_kind=compiler_kind, extra_flags=tc.ir_flags()
                )
            except RuntimeError as exc:
                raise BuildError(str(exc)) from exc
        sys_clang = find_system_clang()
        if sys_clang:
            try:
                return compile_ir_with_clang(ir_text, [sys_clang], compiler_kind=compiler_kind)
            except RuntimeError as exc:
                raise BuildError(str(exc)) from exc
        raise BuildError("PA_LLVM_BACKEND=clang requested, but neither bundled toolchain nor system `clang` was found")

    if backend in ("auto", "llvmlite"):
        try:
            return _ir_to_object_llvmlite(ir_text, compiler_kind)
        except ImportError:
            if backend == "llvmlite":
                raise BuildError("PA_LLVM_BACKEND=llvmlite requested, but `llvmlite` is not installed (`pip install llvmlite`)")

    sys_clang = find_system_clang()
    if sys_clang:
        try:
            return compile_ir_with_clang(ir_text, [sys_clang], compiler_kind=compiler_kind)
        except RuntimeError as exc:
            raise BuildError(str(exc)) from exc

    raise BuildError(
        "no LLVM backend available: install a prebuilt platform wheel of `pa-compiler` (bundles trimmed LLVM), "
        "install `clang`, or install `llvmlite`"
    )


def python_link_info() -> dict:
    """Locate Python headers, link library, and shared runtime library directory across OSes."""
    include = (
        sysconfig.get_paths().get("include")
        or sysconfig.get_config_var("INCLUDEPY")
        or os.path.join(sys.base_prefix, "include")
    )
    ver = sysconfig.get_config_var("LDVERSION") or sysconfig.get_config_var("VERSION") or f"{sys.version_info.major}.{sys.version_info.minor}"
    ver_nodot = f"{sys.version_info.major}{sys.version_info.minor}"

    if sys.platform == "win32":
        lib_name = f"python{ver_nodot}"
        lib_dirs = [d for d in (os.path.join(sys.base_prefix, "libs"), os.path.join(sys.prefix, "libs"),
                                sysconfig.get_config_var("LIBDIR") or "") if d]
        lib_file = ""
        for d in lib_dirs:
            cand = os.path.join(d, f"{lib_name}.lib")
            if os.path.isfile(cand):
                lib_file = cand
                break
        libdir = os.path.dirname(lib_file) if lib_file else (lib_dirs[0] if lib_dirs else "")
        dll_dir = ""
        for d in (sys.base_prefix, os.path.dirname(sys.executable), sys.prefix):
            if d and os.path.isfile(os.path.join(d, f"{lib_name}.dll")):
                dll_dir = d
                break
        return {"include": include, "libdir": libdir, "lib_file": lib_file, "lib_name": lib_name,
                "dll_dir": dll_dir or sys.base_prefix}

    if sys.platform == "darwin":
        lib_name = f"python{ver}"
        ldlib = sysconfig.get_config_var("LDLIBRARY") or ""
        fw_prefix = sysconfig.get_config_var("PYTHONFRAMEWORKPREFIX") or ""
        search_dirs = [d for d in (
            sysconfig.get_config_var("LIBDIR"),
            sysconfig.get_config_var("LIBPL"),
            os.path.join(sys.base_prefix, "lib"),
            os.path.join(sys.prefix, "lib"),
            sys.base_prefix,
        ) if d]
        cands = []
        for d in search_dirs:
            cands.append(os.path.join(d, f"libpython{ver}.dylib"))
            if ldlib:
                cands.append(os.path.join(d, ldlib))
        if fw_prefix and ldlib:
            cands.append(os.path.join(fw_prefix, ldlib))
        cands.append(os.path.join(sys.base_prefix, "Python"))
        lib_file = next((os.path.realpath(c) for c in cands if os.path.isfile(c)), "")
        libdir = os.path.dirname(lib_file) if lib_file else (search_dirs[0] if search_dirs else "")
        return {"include": include, "libdir": libdir, "lib_file": lib_file, "lib_name": lib_name, "dll_dir": libdir}

    libdir = sysconfig.get_config_var("LIBDIR") or os.path.join(sys.base_prefix, "lib")
    so_hits = sorted(glob.glob(os.path.join(libdir, f"libpython{ver}.so*")))
    return {"include": include, "libdir": libdir, "lib_file": so_hits[0] if so_hits else "",
            "lib_name": f"python{ver}", "dll_dir": libdir}


def python_flags() -> tuple:
    info = python_link_info()
    return info["include"], info["libdir"], info["lib_name"]


def _cc_prefix(kind: str, cc: str, *, for_link: bool = False) -> list[str]:
    if kind == "bundled-clang":
        tc = find_bundled_toolchain()
        if tc is not None:
            return [*tc.clang_argv, *(tc.link_flags() if for_link else tc.compile_flags())]
    return [cc]


def _compile_c(kind: str, cc: str, src: str, obj: str, includes=(), defines=()) -> None:
    if kind == "msvc":
        cmd = [cc, "/nologo", "/O2", "/MD", "/c", src, f"/Fo:{obj}"]
        cmd += [f"/I{i}" for i in includes]
        cmd += [f"/D{d}" for d in defines]
    else:
        pic = [] if sys.platform == "win32" else ["-fPIC"]
        cmd = [*_cc_prefix(kind, cc, for_link=False), "-O2", *pic, "-c", src, "-o", obj]
        cmd += [f"-I{i}" for i in includes]
        cmd += [f"-D{d}" for d in defines]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise BuildError(f"C compile failed for {os.path.basename(src)}:\n{r.stderr or r.stdout}")


def _is_mingw_clang(kind: str, cc: str) -> bool:
    if kind == "bundled-clang":
        tc = find_bundled_toolchain()
        if tc is not None and "gnu" in tc.target_triple.lower():
            return True
    if "mingw" in cc.lower():
        return True
    try:
        r = subprocess.run([*_cc_prefix(kind, cc), "-dumpmachine"], capture_output=True, text=True, timeout=5)
        return "mingw" in (r.stdout or "").lower()
    except Exception:
        return False


def _link_binary(kind: str, cc: str, objs: list[str], out: str, shared: bool,
                 paws: set, relocatable: bool, pyinfo: dict, *, stdlib_used: bool = False, net_used: bool = False) -> None:
    libdir = pyinfo.get("libdir", "")
    lib_file = pyinfo.get("lib_file", "")
    lib_name = pyinfo.get("lib_name", "")
    mingw_static = ["-static-libgcc", "-static-libstdc++", "-Wl,-Bstatic", "-lwinpthread", "-Wl,-Bdynamic"]
    fallback_cmd: Optional[list[str]] = None
    cc_cmd = _cc_prefix(kind, cc, for_link=True)

    if sys.platform == "win32":
        need_pylib = bool(paws or shared)
        win_sys_libs: list[str] = []
        if stdlib_used:
            win_sys_libs.extend(["bcrypt.lib", "ws2_32.lib"] if kind == "msvc" else ["-lbcrypt", "-lws2_32"])
        elif net_used:
            win_sys_libs.append("ws2_32.lib" if kind == "msvc" else "-lws2_32")
        if kind == "msvc":
            cmd = [cc, "/nologo", "/MD", *(["/LD"] if shared else []), *objs, f"/Fe:{out}", "/link", *win_sys_libs]
            if need_pylib:
                if libdir:
                    cmd.append(f"/LIBPATH:{libdir}")
                cmd.append(lib_file or f"{lib_name}.lib")
        elif kind in ("clang", "bundled-clang"):
            use_static = _is_mingw_clang(kind, cc)
            py_tail: list[str] = list(win_sys_libs)
            if need_pylib:
                if lib_file:
                    py_tail.append(lib_file)
                else:
                    if libdir:
                        py_tail.append(f"-L{libdir}")
                    py_tail.append(f"-l{lib_name}")
            base = [*cc_cmd, "-O2", *(["-shared"] if shared else []), *objs, "-o", out]
            if use_static:
                cmd = [*base, *mingw_static, *py_tail]
                fallback_cmd = [*base, "-static-libgcc", "-static-libstdc++", *py_tail]
            else:
                cmd = [*base, *py_tail]
        else:  # mingw gcc: statically link GCC/winpthread runtimes so .pyd/.dll/.exe are self-contained
            py_tail = list(win_sys_libs)
            if need_pylib:
                if libdir:
                    py_tail.append(f"-L{libdir}")
                py_tail.append(f"-l{lib_name}")
            base = [*cc_cmd, "-O2", *(["-shared"] if shared else []), *objs, "-o", out, "-lm"]
            cmd = [*base, *mingw_static, *py_tail]
            fallback_cmd = [*base, "-static-libgcc", "-static-libstdc++", *py_tail]
    elif sys.platform == "darwin":
        libs = ["-lm"]
        if paws:
            rpaths = ["-Wl,-rpath,@loader_path", "-Wl,-rpath,@loader_path/../lib"]
            if not relocatable and libdir:
                rpaths.append(f"-Wl,-rpath,{libdir}")
            if lib_file and (os.path.basename(lib_file) == "Python" or not lib_file.endswith(".dylib")):
                libs += [lib_file, *rpaths]
            else:
                if libdir:
                    libs.append(f"-L{libdir}")
                libs += [f"-l{lib_name}", *rpaths]
        elif shared:
            libs.append("-Wl,-undefined,dynamic_lookup")
        cmd = [*cc_cmd, "-O2", *(["-dynamiclib"] if shared else []), *objs, "-o", out, *libs]
    else:
        libs = ["-lm", "-lpthread"]
        if net_used and not paws:
            libs.append("-ldl")
        if paws:
            rpaths = ["-Wl,-rpath,$ORIGIN", "-Wl,-rpath,$ORIGIN/../lib"]
            if not relocatable and libdir:
                rpaths.append(f"-Wl,-rpath,{libdir}")
            libs += [f"-L{libdir}", f"-l{lib_name}", *rpaths, "-ldl", "-lutil"]
        cmd = [*cc_cmd, "-O2", *(["-shared", "-fPIC"] if shared else []), *objs, "-o", out, *libs]

    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode and fallback_cmd is not None and "winpthread" in (r.stderr or r.stdout):
        r = subprocess.run(fallback_cmd, capture_output=True, text=True)
    if r.returncode:
        raise BuildError("link failed:\n" + (r.stderr or r.stdout))

    if sys.platform == "darwin" and paws and relocatable:
        _macos_make_rpath_relative(out)


def _macos_make_rpath_relative(binary: str) -> None:
    """Rewrite absolute Python dylib install names to @rpath/<name> and ad-hoc re-sign."""
    from .doctor import is_python_lib, macho_dynamic
    dyn = macho_dynamic(binary)
    if not dyn:
        return
    changed = False
    for dep in dyn["needed"]:
        if is_python_lib(dep) and dep.startswith("/"):
            new_ref = f"@rpath/{os.path.basename(dep)}"
            r = subprocess.run(["install_name_tool", "-change", dep, new_ref, binary], capture_output=True)
            if r.returncode == 0:
                changed = True
    if changed:
        subprocess.run(["codesign", "--force", "--sign", "-", binary], capture_output=True)


def compile_pa(path: str, out: Optional[str] = None, shared: bool = False, emit_ir: bool = False,
               mode: str = "dev", python_home: Optional[str] = None, python_path: Optional[list] = None,
               relocatable: bool = False, include_dirs: Optional[list] = None, abi3: bool = False,
               bounds_check: bool = False, allow_unsafe: bool = False, strict: bool = False) -> str:
    """Compile a .pa file. Returns the output path (or the IR text when emit_ir).

    dev : deep static lint of every imported .paw + full runtime boundary customs (element scans, big snapshots)
    prod: signature check only + light runtime customs (None/type/range/length; no per-element NaN scans)

    Paths: imported .paw sources are *embedded* in the binary (no source-directory path is baked in). The CPython
    location is resolved at run time: PA_PYTHON_HOME / PA_PYPATH / VIRTUAL_ENV first, then the build-time defaults
    (python_home / python_path, default: this interpreter's prefix and site-packages) if they still exist.
    relocatable=True bakes no Python paths at all (the host must provide the environment variables).
    """
    if mode not in ("dev", "prod"):
        raise BuildError(f"unknown mode '{mode}' (use dev or prod)")
    if (
        os.environ.get("PA_NATIVE") == "1"
        and not allow_unsafe
        and not bounds_check
        and not relocatable
        and not emit_ir
        and os.path.basename(path) != "pac_mini.pa"
    ):
        from .native_backend import native_build
        nres = native_build(
            path,
            out=out,
            shared=shared,
            abi3=abi3,
            emit_ir=False,
            mode=mode,
            include_dirs=include_dirs,
            strict=strict,
        )
        if nres is not None:
            rc, out_val, err_val = nres
            if rc != 0:
                raise BuildError(err_val.strip() or f"pac_mini failed with exit code {rc}")
            return out_val
    with open(path, encoding="utf-8") as f:
        source = f.read()
    dirs = default_search_dirs(path) + list(include_dirs or [])
    diags = check_source(source, path, search_dirs=dirs, allow_unsafe=allow_unsafe, strict=strict)
    errors = [d for d in diags if d.severity == "error"]
    if errors:
        raise BuildError("\n".join(d.brief() for d in errors))
    tree = ast.parse(source, path)
    from .modules import link_modules
    from .validator import Validator
    linked_tree, _, paw_paths = link_modules(tree, path, dirs)
    mutated_map = Validator(linked_tree, DiagnosticSink(source, path), dirs, allow_unsafe=allow_unsafe).mutated
    info = analyze(linked_tree, DiagnosticSink(source, path), source, path, dirs, paw_paths=paw_paths)
    paw_errors = []
    for pm in info.paw.values():
        with open(pm.path, encoding="utf-8") as f:
            paw_errors += [d for d in check_source(f.read(), pm.path, mode=mode, allow_unsafe=allow_unsafe) if d.severity == "error"]
    if paw_errors:
        raise BuildError("\n".join(d.brief() for d in paw_errors))
    try:
        ir_text, paws, stdlib_used, net_used = generate_with_meta(
            linked_tree, info, os.path.basename(path), shared, mode, bounds_check=bounds_check
        )
    except CodegenError as e:
        raise BuildError(f"{path}:{e.line}: error PA_E100: {e}")
    if emit_ir:
        return ir_text
    if sys.platform not in SUPPORTED_PLATFORMS and not os.environ.get("PA_ALLOW_UNSUPPORTED_PLATFORM"):
        raise BuildError(f"pac build supports Linux, macOS, and Windows (platform: {sys.platform}); "
                         "`pac check`, `pac lsp` and `pac build --emit-ir` work everywhere. "
                         "Set PA_ALLOW_UNSUPPORTED_PLATFORM=1 to try anyway.")
    kind, cc = find_c_compiler()
    shared_ext = ".dll" if sys.platform == "win32" else ".dylib" if sys.platform == "darwin" else ".so"
    exe_ext = ".exe" if sys.platform == "win32" else ""
    out = out or os.path.splitext(path)[0] + (shared_ext if shared else exe_ext)
    if sys.platform == "win32" and not shared and not out.lower().endswith(".exe"):
        out += ".exe"

    obj_ext = ".obj" if sys.platform == "win32" else ".o"
    with tempfile.TemporaryDirectory() as tmp:
        obj = os.path.join(tmp, f"pa_prog{obj_ext}")
        with open(obj, "wb") as f:
            f.write(ir_to_object(ir_text, compiler_kind=kind))
        objs = [obj, build_core(tmp, mode, kind, cc)]
        if stdlib_used:
            objs.append(build_stdlib(tmp, mode, kind, cc))
        pyinfo = python_link_info() if (paws or shared) else {}
        if shared and abi3 and sys.platform == "win32" and not paws and pyinfo.get("libdir"):
            py3_lib = os.path.join(pyinfo["libdir"], "python3.lib")
            if os.path.isfile(py3_lib):
                pyinfo = dict(pyinfo, lib_file=py3_lib, lib_name="python3")
        if shared:
            objs.append(build_wrappers(tmp, info, kind, cc, out_path=out, py_include=pyinfo.get("include", ""),
                                       abi3=abi3, mutated_map=mutated_map))
        if paws:
            objs.append(build_bridge(tmp, mode, pyinfo["include"], kind, cc))
            objs.append(build_embed(tmp, info, python_home, python_path, relocatable, kind, cc))
        _link_binary(kind, cc, objs, out, shared, paws, relocatable, pyinfo,
                     stdlib_used=stdlib_used, net_used=net_used)
    return out


def build_core(tmp: str, mode: str, kind: str = "", cc: str = "") -> str:
    if not cc:
        kind, cc = find_c_compiler()
    if kind == "bundled-clang":
        tc = find_bundled_toolchain()
        if tc is not None:
            pre = tc.precompiled_core(mode)
            if pre is not None:
                return str(pre)
    obj = os.path.join(tmp, "runtime_core" + (".obj" if sys.platform == "win32" else ".o"))
    _compile_c(kind, cc, CORE_C, obj, defines=[f"PA_MODE_PROD={1 if mode == 'prod' else 0}"])
    return obj


def build_stdlib(tmp: str, mode: str, kind: str = "", cc: str = "") -> str:
    if not cc:
        kind, cc = find_c_compiler()
    obj = os.path.join(tmp, "runtime_stdlib" + (".obj" if sys.platform == "win32" else ".o"))
    _compile_c(kind, cc, STDLIB_C, obj, defines=[f"PA_MODE_PROD={1 if mode == 'prod' else 0}"])
    return obj


def c_type(t) -> str:
    from .types import F32, F64, I32, I64, U8, U32, U64, BOOL, VOID, ViewT, Span, Vec, is_csr, is_scalar_struct, resolve
    t = resolve(t)
    table = {I32: "int32_t", I64: "int64_t", U8: "uint8_t", U32: "uint32_t", U64: "uint64_t",
             F32: "float", F64: "double", BOOL: "_Bool", VOID: "void"}
    if t in table:
        return table[t]
    if isinstance(t, (Span, ViewT)):
        return "pa_span"
    if is_csr(t):
        return "pa_csr"
    if isinstance(t, Vec):
        return "pa_vec"
    if is_scalar_struct(t):
        return f"pa_struct_{t.name}"
    return "void *"


def _c_struct_field_type(t) -> str:
    from .types import BOOL, resolve
    rt = resolve(t)
    return "uint8_t" if rt == BOOL else c_type(rt)


def _pyext_mod_name(out_path: str) -> str:
    import re
    base = os.path.basename(out_path).split(".")[0] if out_path else ""
    return base if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", base) else ""


def _pyext_source(info, mod_name: str, abi3: bool = False, mutated_map: Optional[dict] = None) -> list[str]:
    """Generate CPython PyInit_<mod_name> wrapper methods so `import <mod_name>` works with zero ctypes.

    Supports bidirectional zero-copy interop via Python Buffer Protocol, __array_interface__ v3, and DLPack v0.8/v1.0.
    """
    from .paw import ELEM_CODES
    from .types import BOOL, F32, F64, I32, I64, STR_VIEW, U8, U32, U64, VOID, Span, StrOwned, Vec, is_csr, is_scalar_struct, resolve
    scalars = (I32, I64, U8, U32, U64, F32, F64, BOOL)
    mutated_map = mutated_map or {}

    def param_ok(t) -> bool:
        rt = resolve(t)
        return rt in scalars or rt == STR_VIEW or (isinstance(rt, Span) and resolve(rt.elem) in scalars)

    def is_scalar_vec(rt) -> bool:
        return isinstance(rt, Vec) and not isinstance(rt, StrOwned) and not is_csr(rt) and resolve(rt.elem) in scalars

    def is_scalar_csr(rt) -> bool:
        return is_csr(rt) and resolve(resolve(rt.elem).elem) in scalars

    def ret_ok(t) -> bool:
        rt = resolve(t)
        return rt in (*scalars, VOID, STR_VIEW) or is_scalar_vec(rt) or is_scalar_csr(rt) or is_scalar_struct(rt)

    lines = [
        *(["#define Py_LIMITED_API 0x030B0000"] if abi3 else []),
        "#define PY_SSIZE_T_CLEAN",
        "#include <Python.h>",
        "#include <limits.h>",
        '#include "runtime_interop.h"',
        "extern int32_t pa_error_code(void);",
        "extern const char *pa_error_message(void);",
        "extern void pa_error_clear(void);",
        "static PyObject *_pa_buf_type = NULL;",
        "static PyObject *_pa_csr_type = NULL;",
    ]
    methods = []
    for name, fi in info.funcs.items():
        if not fi.exported:
            continue
        pitems = [(pn, resolve(pt)) for pn, pt in fi.params.items()]
        ptypes = [pt for _, pt in pitems]
        rt = resolve(fi.ret)
        if not ret_ok(rt) or not all(param_ok(t) for t in ptypes):
            continue
        nargs = len(ptypes)
        mut_params = mutated_map.get(name, set())
        lines.append(f"static PyObject *pa_py_{name}(PyObject *self, PyObject *args) {{")
        lines.append("    (void)self;")
        if nargs == 0:
            lines.append('    if (!PyArg_ParseTuple(args, "")) return NULL;')
        else:
            obj_vars = ", ".join(f"*o{i}" for i in range(nargs))
            fmt = "O" * nargs
            ptrs = ", ".join(f"&o{i}" for i in range(nargs))
            lines.append(f"    PyObject {obj_vars};")
            lines.append(f'    if (!PyArg_ParseTuple(args, "{fmt}", {ptrs})) return NULL;')
        buf_indices = []
        mut_buf_indices = []
        for i, (pn, pt) in enumerate(pitems):
            if isinstance(pt, Span):
                buf_indices.append(i)
                if pn in mut_params:
                    mut_buf_indices.append(i)
                lines.append(f"    PaSpanLease l{i};")
                lines.append(f"    memset(&l{i}, 0, sizeof(l{i}));")
        cleanup = " ".join(f"_pa_release_span(&l{i});" for i in buf_indices)
        fail = f"{{ {cleanup} return NULL; }}" if cleanup else "return NULL;"
        for i, (pn, pt) in enumerate(pitems):
            ct = c_type(pt)
            if pt == BOOL:
                lines.append(f"    int b{i} = PyObject_IsTrue(o{i}); if (b{i} < 0) {fail}")
                lines.append(f"    _Bool a{i} = (b{i} != 0);")
            elif pt == U64:
                lines.append(f"    unsigned long long u{i} = PyLong_AsUnsignedLongLong(o{i}); if (PyErr_Occurred()) {fail}")
                lines.append(f"    uint64_t a{i} = (uint64_t)u{i};")
            elif pt in (I32, I64, U8, U32):
                lines.append(f"    long long iv{i} = PyLong_AsLongLong(o{i}); if (PyErr_Occurred()) {fail}")
                if pt == U8:
                    lines.append(f'    if (iv{i} < 0 || iv{i} > 255) {{ PyErr_SetString(PyExc_OverflowError, "value out of range for uint8 (0..255)"); {cleanup} return NULL; }}')
                elif pt == I32:
                    lines.append(f'    if (iv{i} < INT32_MIN || iv{i} > INT32_MAX) {{ PyErr_SetString(PyExc_OverflowError, "value out of range for int32"); {cleanup} return NULL; }}')
                elif pt == U32:
                    lines.append(f'    if (iv{i} < 0 || iv{i} > (long long)UINT32_MAX) {{ PyErr_SetString(PyExc_OverflowError, "value out of range for uint32"); {cleanup} return NULL; }}')
                lines.append(f"    {ct} a{i} = ({ct})iv{i};")
            elif pt in (F32, F64):
                lines.append(f"    double fv{i} = PyFloat_AsDouble(o{i}); if (PyErr_Occurred()) {fail}")
                lines.append(f"    {ct} a{i} = ({ct})fv{i};")
            elif pt == STR_VIEW:
                lines.append(f"    Py_ssize_t sl{i} = 0; const char *sp{i} = PyUnicode_AsUTF8AndSize(o{i}, &sl{i}); if (!sp{i}) {fail}")
                lines.append(f"    pa_span a{i} = {{ (void *)sp{i}, (int64_t)sl{i} }};")
            elif isinstance(pt, Span):
                et = resolve(pt.elem)
                ecode = ELEM_CODES[et.name]
                writable = 1 if pn in mut_params else 0
                lines.append(f"    if (!_pa_acquire_span(o{i}, {ecode}, {writable}, &l{i})) {fail}")
                lines.append(f"    pa_span a{i} = {{ l{i}.buf, l{i}.len }};")
        if mut_buf_indices and len(buf_indices) >= 2:
            checked_pairs = set()
            for mi in mut_buf_indices:
                for oj in buf_indices:
                    if mi == oj:
                        continue
                    pair = (min(mi, oj), max(mi, oj))
                    if pair in checked_pairs:
                        continue
                    checked_pairs.add(pair)
                    lines.append(
                        f"    if (l{mi}.nbytes > 0 && l{oj}.nbytes > 0 && "
                        f"(uintptr_t)l{mi}.buf < (uintptr_t)l{oj}.buf + l{oj}.nbytes && "
                        f"(uintptr_t)l{oj}.buf < (uintptr_t)l{mi}.buf + l{mi}.nbytes) "
                        f'{{ PyErr_SetString(PyExc_ValueError, "overlapping/aliased buffers passed to mutated span parameter"); {cleanup} return NULL; }}'
                    )
        call_args = ", ".join(f"a{i}" for i in range(nargs))
        if rt == VOID:
            lines.append(f"    {name}({call_args});")
        else:
            lines.append(f"    {c_type(rt)} r = {name}({call_args});")
        if cleanup:
            lines.append(f"    {cleanup}")
        lines.append("    if (pa_error_code() != 0) {")
        if is_scalar_vec(rt):
            lines.append("        if (r.p) free(r.p);")
        elif is_scalar_csr(rt):
            lines.append("        if (r.data.p) free(r.data.p);")
            lines.append("        if (r.offsets.p) free(r.offsets.p);")
        lines.append('        const char *m = pa_error_message();')
        lines.append('        PyErr_SetString(PyExc_RuntimeError, (m && *m) ? m : "Pa runtime fault");')
        lines.append("        pa_error_clear();")
        lines.append("        return NULL;")
        lines.append("    }")
        if rt == VOID:
            lines.append("    Py_RETURN_NONE;")
        elif rt == BOOL:
            lines.append("    return PyBool_FromLong(r != 0);")
        elif rt == U64:
            lines.append("    return PyLong_FromUnsignedLongLong((unsigned long long)r);")
        elif rt in (I32, I64, U8, U32):
            lines.append("    return PyLong_FromLongLong((long long)r);")
        elif rt in (F32, F64):
            lines.append("    return PyFloat_FromDouble((double)r);")
        elif rt == STR_VIEW:
            lines.append("    return PyUnicode_FromStringAndSize((const char *)r.p, (Py_ssize_t)r.n);")
        elif is_scalar_vec(rt):
            ecode = ELEM_CODES[resolve(rt.elem).name]
            lines.append(f"    return _pa_buffer_new_owned(_pa_buf_type, r.p, r.n, r.cap, {ecode});")
        elif is_scalar_csr(rt):
            ecode = ELEM_CODES[resolve(resolve(rt.elem).elem).name]
            lines.append(
                f"    return _pa_csr_new_owned(_pa_csr_type, _pa_buf_type, "
                f"r.data.p, r.data.n, r.data.cap, {ecode}, r.offsets.p, r.offsets.n, r.offsets.cap);"
            )
        elif is_scalar_struct(rt):
            nfields = len(rt.fields)
            lines.append(f"    PyObject *tup = PyTuple_New({nfields});")
            lines.append("    if (!tup) return NULL;")
            for fi_idx, (_, ft) in enumerate(rt.fields):
                rft = resolve(ft)
                if rft == BOOL:
                    box = f"PyBool_FromLong(r.f{fi_idx} != 0)"
                elif rft == U64:
                    box = f"PyLong_FromUnsignedLongLong((unsigned long long)r.f{fi_idx})"
                elif rft in (I32, I64, U8, U32):
                    box = f"PyLong_FromLongLong((long long)r.f{fi_idx})"
                else:
                    box = f"PyFloat_FromDouble((double)r.f{fi_idx})"
                lines.append(
                    f"    {{ PyObject *_fv = {box}; if (!_fv) {{ Py_DECREF(tup); return NULL; }} PyTuple_SetItem(tup, {fi_idx}, _fv); }}"
                )
            lines.append("    return tup;")
        lines.append("}")
        methods.append(f'    {{"{name}", pa_py_{name}, METH_VARARGS, NULL}},')
    lines.append("static PyMethodDef _pa_py_methods[] = {")
    lines.extend(methods)
    lines.append("    {NULL, NULL, 0, NULL}")
    lines.append("};")
    lines.append(f'static struct PyModuleDef _pa_py_module = {{ PyModuleDef_HEAD_INIT, "{mod_name}", NULL, -1, _pa_py_methods }};')
    lines.append(f"PyMODINIT_FUNC PyInit_{mod_name}(void) {{")
    lines.append("    PyObject *m = PyModule_Create(&_pa_py_module);")
    lines.append("    if (!m) return NULL;")
    lines.append(f'    if (!_pa_buf_type) _pa_buf_type = _pa_create_buffer_type("{mod_name}.PaBuffer");')
    lines.append(f'    if (!_pa_csr_type) _pa_csr_type = _pa_create_csr_type("{mod_name}.PaCSR");')
    lines.append("    if (!_pa_buf_type || !_pa_csr_type) { Py_DECREF(m); return NULL; }")
    lines.append("    Py_INCREF(_pa_buf_type);")
    lines.append('    if (PyModule_AddObject(m, "PaBuffer", _pa_buf_type) < 0) { Py_DECREF(_pa_buf_type); Py_DECREF(m); return NULL; }')
    lines.append("    Py_INCREF(_pa_csr_type);")
    lines.append('    if (PyModule_AddObject(m, "PaCSR", _pa_csr_type) < 0) { Py_DECREF(_pa_csr_type); Py_DECREF(m); return NULL; }')
    lines.append("    return m;")
    lines.append("}")
    return lines


def wrapper_source(info, py_mod_name: str = "", abi3: bool = False, mutated_map: Optional[dict] = None) -> str:
    """C wrappers for @export functions: guard (setjmp) + optional CPython PyInit_<mod> for direct `import`."""
    from .types import is_scalar_struct, resolve
    out = [
        "#include <setjmp.h>",
        "#include <stdint.h>",
        "#include <string.h>",
        "#ifdef _WIN32",
        "#define PA_EXPORT __declspec(dllexport)",
        "#else",
        '#define PA_EXPORT __attribute__((visibility("default")))',
        "#endif",
        "typedef struct { void *p; int64_t n; } pa_span;",
        "typedef struct { void *p; int64_t n; int64_t cap; } pa_vec;",
        "typedef struct { pa_vec data; pa_vec offsets; } pa_csr;",
        "typedef struct PaGuard { jmp_buf jb; struct PaGuard *prev; void *raii_mark; } PaGuard;",
        "extern void pa_guard_enter(PaGuard *); extern void pa_guard_leave(PaGuard *);",
    ]
    seen_structs: set[str] = set()
    for fi in info.funcs.values():
        if not fi.exported:
            continue
        rt = resolve(fi.ret)
        if is_scalar_struct(rt) and rt.name not in seen_structs:
            seen_structs.add(rt.name)
            fields_c = "; ".join(
                f"{_c_struct_field_type(ft)} f{i} /* {fn_} */"
                for i, (fn_, ft) in enumerate(rt.fields)
            )
            out.append(f"typedef struct {{ {fields_c}; }} pa_struct_{rt.name};")
    for name, fi in info.funcs.items():
        if not fi.exported:
            continue
        ret = c_type(fi.ret)
        ret_by_out = ret in ("pa_span", "pa_vec", "pa_csr") or is_scalar_struct(fi.ret)
        params = [(c_type(t), f"a{i}") for i, t in enumerate(fi.params.values())]
        decl = ", ".join(f"{t} {n}" for t, n in params) or "void"
        abi_ret = "void" if ret_by_out else ret
        abi_params = ([f"{ret} *"] if ret_by_out else []) + [
            "const pa_span *" if t == "pa_span" else t for t, _ in params
        ]
        abi_decl = ", ".join(abi_params) or "void"
        call_args = (["&_out"] if ret_by_out else []) + [
            f"&{n}" if t == "pa_span" else n for t, n in params
        ]
        call = ", ".join(call_args)
        out.append(f"{abi_ret} pa_abi_{name}({abi_decl});")
        body = [f"PA_EXPORT {ret} {name}({decl}) {{", "    PaGuard _g;", "    pa_guard_enter(&_g);"]
        if ret == "void":
            body += [
                "    if (setjmp(_g.jb)) { pa_guard_leave(&_g); return; }",
                f"    pa_abi_{name}({call});",
                "    pa_guard_leave(&_g);",
            ]
        elif ret_by_out:
            body += [
                f"    if (setjmp(_g.jb)) {{ pa_guard_leave(&_g); {ret} z; memset(&z, 0, sizeof(z)); return z; }}",
                f"    {ret} _out; memset(&_out, 0, sizeof(_out));",
                f"    pa_abi_{name}({call});",
                "    pa_guard_leave(&_g);",
                "    return _out;",
            ]
        else:
            body += [
                "    if (setjmp(_g.jb)) { pa_guard_leave(&_g); return 0; }",
                f"    {ret} r = pa_abi_{name}({call});",
                "    pa_guard_leave(&_g);",
                "    return r;",
            ]
        out += body + ["}"]
    if py_mod_name:
        out += _pyext_source(info, py_mod_name, abi3=abi3, mutated_map=mutated_map)
    return "\n".join(out) + "\n"


def build_wrappers(tmp: str, info, kind: str = "", cc: str = "", out_path: str = "", py_include: str = "",
                   abi3: bool = False, mutated_map: Optional[dict] = None) -> str:
    if not cc:
        kind, cc = find_c_compiler()
    ext = ".obj" if sys.platform == "win32" else ".o"
    src, obj = os.path.join(tmp, "pa_wrappers.c"), os.path.join(tmp, f"pa_wrappers{ext}")
    has_py_h = bool(py_include and os.path.isfile(os.path.join(py_include, "Python.h")))
    py_mod_name = _pyext_mod_name(out_path) if has_py_h else ""
    with open(src, "w", encoding="utf-8") as f:
        f.write(wrapper_source(info, py_mod_name=py_mod_name, abi3=abi3, mutated_map=mutated_map))
    inc_dirs = [py_include, os.path.dirname(__file__)] if py_mod_name else ()
    _compile_c(kind, cc, src, obj, includes=inc_dirs)
    return obj


def c_string_literal(data: bytes) -> str:
    """Escape bytes as adjacent C string literals (octal escapes; no trigraph / hex-continuation pitfalls)."""
    chunks, cur = [], []
    for b in data:
        cur.append(chr(b) if 32 <= b < 127 and b not in (34, 92, 63) else f"\\{b:03o}")
        if len(cur) >= 60:
            chunks.append("".join(cur))
            cur = []
    chunks.append("".join(cur))
    return "\n".join(f'"{c}"' for c in chunks)


def embed_source(info, pyhome: str = "", pypath: str = "") -> str:
    """C table of imported .paw sources and baked CPython fallback paths (no command-line quoting issues)."""
    rows, seen = [], set()
    for alias, pm in info.paw.items():
        if pm.name in seen:
            continue
        seen.add(pm.name)
        with open(pm.path, "rb") as f:
            rows.append(f'    {{ "{pm.name}",\n{c_string_literal(f.read())} }},')
    return (
        f"const char pa_baked_pyhome[] =\n{c_string_literal(pyhome.encode('utf-8'))};\n"
        f"const char pa_baked_pypath[] =\n{c_string_literal(pypath.encode('utf-8'))};\n"
        "typedef struct { const char *name; const char *src; } PaEmbed;\n"
        "const PaEmbed pa_embedded_paw[] = {\n" + "\n".join(rows) + "\n    { 0, 0 }\n};\n"
    )


def default_python_paths() -> list:
    paths = sysconfig.get_paths()
    return [p for p in dict.fromkeys([paths.get("purelib"), paths.get("platlib")]) if p]


def build_embed(tmp: str, info, python_home: Optional[str] = None,
                python_path: Optional[list] = None, relocatable: bool = False,
                kind: str = "", cc: str = "") -> str:
    if not cc:
        kind, cc = find_c_compiler()
    home = "" if relocatable else (python_home or sys.base_prefix)
    pypath = "" if relocatable else os.pathsep.join(python_path if python_path is not None else default_python_paths())
    ext = ".obj" if sys.platform == "win32" else ".o"
    src, obj = os.path.join(tmp, "pa_paw_embed.c"), os.path.join(tmp, f"pa_paw_embed{ext}")
    with open(src, "w", encoding="utf-8") as f:
        f.write(embed_source(info, home, pypath))
    _compile_c(kind, cc, src, obj)
    return obj


def build_bridge(tmp: str, mode: str = "dev", include: Optional[str] = None,
                 kind: str = "", cc: str = "") -> str:
    if not cc:
        kind, cc = find_c_compiler()
    inc = include or python_link_info()["include"]
    ext = ".obj" if sys.platform == "win32" else ".o"
    obj = os.path.join(tmp, f"runtime_bridge{ext}")
    _compile_c(
        kind, cc, BRIDGE_C, obj,
        includes=[inc, os.path.dirname(__file__)],
        defines=[
            f"PA_MODE_PROD={1 if mode == 'prod' else 0}",
            f"PA_DEEP_CHECKS={1 if mode == 'dev' else 0}",
            f"PA_SNAP_LIMIT={1024 if mode == 'dev' else 16}",
        ],
    )
    return obj
