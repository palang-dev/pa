"""pac: check [--ai-diagnostic] | run | build [-o bin | --shared] | doctor | bundle | lsp | skill"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

from .autofix import autofix_file
from .diagnostics import select_root_cause_tickets
from .validator import check_file


def collect(paths: list) -> list:
    out = []
    for p in paths:
        if os.path.isdir(p):
            for root, _, files in os.walk(p):
                if any(x in root for x in (".venv", "__pycache__", ".git")):
                    continue
                out += [os.path.join(root, f) for f in sorted(files) if f.endswith((".pa", ".paw"))]
        else:
            out.append(p)
    return out


def _use_native(args) -> bool:
    from .native_backend import is_native_enabled
    return is_native_enabled(args)


def _native_explicit(args) -> bool:
    from .native_backend import is_native_explicit
    return is_native_explicit(args)


def cmd_check(args) -> int:
    files = collect(args.paths)
    want_native = _use_native(args) and not args.allow_unsafe
    if want_native and not _native_explicit(args):
        # Preserve rich Python diagnostic tickets (PA_E030 @struct surgery / source_context / PA_E071 autofix)
        if args.ai_diagnostic or args.compact or args.max_tickets is not None or args.fix:
            want_native = False
    if want_native:
        from .native_backend import native_check
        rc = native_check(
            files,
            fix=args.fix,
            strict=args.strict,
            ai_diagnostic=args.ai_diagnostic,
            compact=args.compact,
            max_tickets=args.max_tickets,
            include_dirs=args.include or None,
        )
        if rc is not None:
            return rc
    diags = []
    if args.fix:
        for f in files:
            applied = autofix_file(f, include_dirs=args.include or None)
            if applied:
                for fx in applied:
                    print(f"{f}:{fx['line']}: fixed {fx['code']}: {fx['description']}", file=sys.stderr)
    for f in files:
        diags += check_file(f, mode=args.mode, include_dirs=args.include or None,
                            allow_unsafe=args.allow_unsafe, strict=args.strict)
    has_err = any(d.severity == "error" for d in diags)
    limit = args.max_tickets
    if limit is None and args.compact:
        limit = 1
    shown = (
        select_root_cause_tickets(diags, limit, primary_files=set(files))
        if limit
        else diags
    )
    if args.ai_diagnostic or args.compact:
        if args.compact:
            target_file = files[0] if len(files) == 1 else None
            force_file = len(files) > 1
            print(
                json.dumps(
                    [d.to_compact_dict(target_file=target_file, force_file=force_file) for d in shown],
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        else:
            print(json.dumps([d.to_dict() for d in shown], ensure_ascii=False, indent=2))
    else:
        verbose = bool(getattr(args, "verbose", False))
        if verbose:
            for d in shown:
                print(d.brief())
        else:
            warn_counts: dict[tuple[str, str], int] = {}
            suppressed: dict[tuple[str, str], int] = {}
            for d in shown:
                if d.severity == "warning":
                    loc = getattr(d, "location", None)
                    wfile = loc.get("file", "") if isinstance(loc, dict) else getattr(loc, "file", "")
                    key = (wfile, d.code)
                    cnt = warn_counts.get(key, 0) + 1
                    warn_counts[key] = cnt
                    if cnt > 3:
                        suppressed[key] = suppressed.get(key, 0) + 1
                        continue
                print(d.brief())
            for (wfile, wcode), extra in suppressed.items():
                prefix = f"{wfile}: " if wfile else ""
                print(f"{prefix}... (+{extra} more {wcode} warnings; pass --verbose to show all)")
    return 1 if has_err else 0


def cmd_build(args) -> int:
    backend = getattr(args, "backend", "auto")
    target = getattr(args, "target", None)
    if (
        _use_native(args)
        and not args.allow_unsafe
        and not args.bounds_check
        and not args.relocatable
        and not args.python_home
        and not args.python_path
    ):
        from .native_backend import native_build
        nres = native_build(
            args.file,
            out=args.output,
            shared=args.shared,
            abi3=args.abi3,
            emit_ir=args.emit_ir,
            mode=args.mode,
            backend=backend,
            target=target,
            include_dirs=args.include or None,
            strict=args.strict,
        )
        if nres is not None:
            rc, out_val, err_val = nres
            if rc != 0:
                if err_val:
                    sys.stderr.write(err_val)
                return rc
            print(out_val, end="" if (args.emit_ir and out_val.endswith("\n")) else "\n")
            return 0
    if target or backend == "fast":
        what = f"--target {target}" if target else "--backend fast"
        print(
            f"error: {what} requires the self-hosted pac_mini native backend "
            "(unavailable or incompatible with Python-only flags/.paw imports)",
            file=sys.stderr,
        )
        return 1
    from .build import BuildError, compile_pa
    try:
        py_mode = "prod" if args.mode == "auto" else args.mode
        out = compile_pa(args.file, out=args.output, shared=args.shared, emit_ir=args.emit_ir, mode=py_mode,
                         python_home=args.python_home, python_path=args.python_path or None,
                         relocatable=args.relocatable, include_dirs=args.include or None, abi3=args.abi3,
                         bounds_check=args.bounds_check, allow_unsafe=args.allow_unsafe, strict=args.strict)
    except BuildError as e:
        print(e, file=sys.stderr)
        return 1
    print(out)
    if args.relocatable and not args.emit_ir and not args.shared:
        from .doctor import relocatable_notice
        note = relocatable_notice(out)
        if note:
            print(note, file=sys.stderr)
    return 0


def cmd_run(args) -> int:
    from .build import BuildError, compile_pa
    exe_ext = ".exe" if sys.platform == "win32" else ""
    stem = os.path.splitext(os.path.basename(args.file))[0] or "pa_app"
    prog_args = list(args.prog_args or [])
    if prog_args and prog_args[0] == "--":
        prog_args = prog_args[1:]
    backend = getattr(args, "backend", "auto")
    if _use_native(args) and not args.allow_unsafe and not args.bounds_check:
        from .native_backend import native_run
        rc = native_run(
            args.file,
            mode=args.mode,
            backend=backend,
            include_dirs=args.include or None,
            strict=args.strict,
            prog_args=prog_args,
        )
        if rc is not None:
            return rc
    if backend == "fast":
        print(
            "error: --backend fast requires the self-hosted pac_mini native backend "
            "(unavailable or incompatible with Python-only flags/.paw imports)",
            file=sys.stderr,
        )
        return 1
    with tempfile.TemporaryDirectory(prefix="pac_run_") as tmp:
        out_bin = os.path.join(tmp, f"{stem}{exe_ext}")
        try:
            py_mode = "prod" if args.mode == "auto" else args.mode
            built = compile_pa(
                args.file,
                out=out_bin,
                mode=py_mode,
                include_dirs=args.include or None,
                bounds_check=args.bounds_check,
                allow_unsafe=args.allow_unsafe,
                strict=args.strict,
            )
        except BuildError as e:
            print(e, file=sys.stderr)
            return 1
        res = subprocess.run([built, *prog_args])
        return res.returncode


def cmd_doctor(args) -> int:
    from .doctor import check_binary, check_environment
    rep = check_binary(args.binary) if args.binary else check_environment()
    print(rep.text())
    return 0 if rep.ok else 1


def cmd_bundle(args) -> int:
    from .doctor import bundle
    rep = bundle(args.binary, dest=args.dest, with_stdlib=args.with_stdlib)
    print(rep.text())
    return 0 if rep.ok else 1


def cmd_lsp(args) -> int:
    from .lsp_server import main as lsp_main
    lsp_main(include_dirs=args.include or None)
    return 0


def cmd_skill(args) -> int:
    from .skills_cmd import run_skill_cmd
    rc, out, err = run_skill_cmd(
        name=args.name,
        list_only=args.list,
        output=args.output,
        install=args.install,
        global_install=args.global_install,
    )
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return rc


def cmd_sig(args) -> int:
    as_pai = getattr(args, "pai", False)
    include_private = getattr(args, "include_private", False)
    output = getattr(args, "output", None)
    if _use_native(args):
        from .native_backend import native_sig
        rc = native_sig(
            args.target,
            as_json=args.json,
            as_pai=as_pai,
            include_private=include_private,
            output=output,
            include_dirs=args.include or None,
        )
        if rc is not None:
            return rc
    from .sig_cmd import collect_pai_modules, collect_signatures, format_pai, format_signatures
    if as_pai:
        mods = collect_pai_modules(
            args.target,
            include_dirs=args.include or None,
            include_private=include_private,
        )
        if not mods:
            print(f"error: no .pa or .paw module found for '{args.target}'", file=sys.stderr)
            return 1
        text = format_pai(mods)
    else:
        entries = collect_signatures(
            args.target,
            include_dirs=args.include or None,
            include_private=include_private,
        )
        if not entries:
            print(f"error: no .pa or .paw module found for '{args.target}'", file=sys.stderr)
            return 1
        text = format_signatures(entries, as_json=args.json)
    if output:
        with open(output, "w", encoding="utf-8") as f:
            f.write(text if text.endswith("\n") else text + "\n")
    else:
        print(text)
    return 0


def cmd_test(args) -> int:
    if _use_native(args):
        from .native_backend import native_test
        rc = native_test(
            args.file,
            mode=args.mode,
            backend=getattr(args, "backend", "auto"),
            include_dirs=args.include or None,
        )
        if rc is not None:
            return rc
    print("error: self-hosted pac_mini backend unavailable for `pac test`", file=sys.stderr)
    return 1


def cmd_init(args) -> int:
    if _use_native(args):
        from .native_backend import native_init
        rc = native_init(args.dir)
        if rc is not None:
            return rc
    target = args.dir or "."
    os.makedirs(target, exist_ok=True)
    main_pa = os.path.join(target, "main.pa")
    if not os.path.exists(main_pa):
        with open(main_pa, "w", encoding="utf-8") as f:
            f.write('def add(a, b) -> int:\n    return a + b\n\ndef main() -> int:\n    print("Hello from Pa!", add(20, 22))\n    return 0\n')
        print(f"created {main_pa}")
    gi = os.path.join(target, ".gitignore")
    if not os.path.exists(gi):
        with open(gi, "w", encoding="utf-8") as f:
            f.write("*.o\n*.ll\n*.so\n*_wrappers.c\na.out\n")
        print(f"created {gi}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pac", description="Pa language compiler")
    from . import __version__
    ap.add_argument("--version", action="version", version=f"pac {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="front-end checks")
    c.add_argument("paths", nargs="+")
    c.add_argument("--ai-diagnostic", action="store_true", help="emit JSON repair tickets")
    c.add_argument("--compact", action="store_true", help="emit minimal-token compact tickets with rule_doc routing (defaults to --max-tickets 1)")
    c.add_argument("--max-tickets", type=int, default=None, help="fail-fast cap on emitted diagnostic tickets (0 = unlimited; default 1 with --compact)")
    c.add_argument("--fix", action="store_true", help="auto-fix deterministic issues (import math, a[-k], non-aliasing missing mut()) in place before checking")
    c.add_argument("--mode", choices=("dev", "prod"), default="dev", help="dev: deep .paw In->Out lint (default)")
    c.add_argument("-I", "--include", action="append", help="extra directory to search for .pa modules (repeatable)")
    c.add_argument("--allow-unsafe", action="store_true", help="allow raw alloc/free pointers and audited unsafe .paw calls")
    c.add_argument("--strict", action="store_true", help="promote soft readability warnings (PA_W051/W060/W061/W062) to errors")
    c.add_argument("--verbose", action="store_true", help="show all repeated soft warnings without collapsing")
    c.add_argument("--native", action="store_true", help="force the zero-Python self-hosted pac_mini backend (default on POSIX)")
    c.add_argument("--python-backend", action="store_true", help="use the reference Python compiler backend (or set PA_NATIVE=0)")
    c.set_defaults(fn=cmd_check)
    b = sub.add_parser("build", help="compile a .pa file")
    b.add_argument("file")
    b.add_argument("-o", "--output")
    b.add_argument("--mode", choices=("dev", "prod", "auto"), default="dev",
                   help="dev: fast zero-libc native / deep .paw lint + bounds checks; prod: LLVM -O2; auto: tiered fast/LLVM routing")
    b.add_argument("--backend", choices=("auto", "fast", "llvm"), default="auto",
                   help="codegen backend: auto (fast in dev on Linux x86-64/ARM64, llvm in prod), fast (zero-libc native), or llvm")
    b.add_argument("--target", choices=("x86_64-linux", "aarch64-linux", "arm64-linux", "aarch64-macos", "arm64-macos"),
                   help="cross-compile target for zero-libc fast backend (x86_64-linux | aarch64-linux | aarch64-macos)")
    b.add_argument("-I", "--include", action="append", help="extra directory to search for .pa modules (repeatable)")
    b.add_argument("--bounds-check", action="store_true",
                   help="keep runtime array/Vec/span index bounds checks even in --mode prod")
    b.add_argument("--allow-unsafe", action="store_true",
                   help="allow raw alloc/free pointers and audited unsafe .paw calls")
    b.add_argument("--strict", action="store_true",
                   help="promote soft readability warnings (PA_W051/W060/W061/W062) to errors")
    b.add_argument("--python-home", help="default CPython prefix baked as a run-time fallback (PA_PYTHON_HOME overrides)")
    b.add_argument("--python-path", action="append", help="default sys.path entry baked as a fallback (repeatable; PA_PYPATH overrides)")
    b.add_argument("--relocatable", action="store_true", help="bake no Python paths at all (rely on PA_PYTHON_HOME / PA_PYPATH / VIRTUAL_ENV)")
    b.add_argument("--shared", action="store_true", help="build a shared library of @export functions")
    b.add_argument("--abi3", action="store_true",
                   help="with --shared, target CPython Limited API (cp311-abi3, Py_LIMITED_API=0x030B0000)")
    b.add_argument("--emit-ir", action="store_true", help="print LLVM IR instead of linking")
    b.add_argument("--native", action="store_true", help="force the zero-Python self-hosted pac_mini backend (default on POSIX; auto-falls back for .paw)")
    b.add_argument("--python-backend", action="store_true", help="use the reference Python compiler backend (or set PA_NATIVE=0)")
    b.set_defaults(fn=cmd_build)
    r = sub.add_parser("run", help="compile a .pa file to a temp dir, execute it, and clean up")
    r.add_argument("file")
    r.add_argument("--mode", choices=("dev", "prod", "auto"), default="dev",
                   help="dev: fast zero-toolchain x86-64 + bounds checks (default); prod: optimized LLVM -O2; auto: tiered fast/LLVM routing")
    r.add_argument("--backend", choices=("auto", "fast", "llvm"), default="auto",
                   help="codegen backend: auto (fast in dev on Linux x86-64, llvm in prod), fast (zero-toolchain x86-64), or llvm")
    r.add_argument("-I", "--include", action="append", help="extra directory to search for .pa modules (repeatable)")
    r.add_argument("--bounds-check", action="store_true",
                   help="keep runtime array/Vec/span index bounds checks even in --mode prod")
    r.add_argument("--allow-unsafe", action="store_true",
                   help="allow raw alloc/free pointers and audited unsafe .paw calls")
    r.add_argument("--strict", action="store_true",
                   help="promote soft readability warnings (PA_W051/W060/W061/W062) to errors")
    r.add_argument("--native", action="store_true",
                   help="force the zero-Python self-hosted pac_mini backend (default on POSIX; auto-falls back for .paw)")
    r.add_argument("--python-backend", action="store_true",
                   help="use the reference Python compiler backend (or set PA_NATIVE=0)")
    r.add_argument("prog_args", nargs=argparse.REMAINDER, help="optional arguments forwarded after `--`")
    r.set_defaults(fn=cmd_run)
    d = sub.add_parser("doctor", help="diagnose the build environment, or why a built binary cannot start")
    d.add_argument("binary", nargs="?", help="a binary built by pac (omit to check this machine)")
    d.set_defaults(fn=cmd_doctor)
    bu = sub.add_parser("bundle", help="copy libpython (and optionally the stdlib) next to a binary")
    bu.add_argument("binary")
    bu.add_argument("--dest", help="directory to bundle into (default: the binary's directory)")
    bu.add_argument("--with-stdlib", action="store_true", help="also ship a trimmed stdlib as <dest>/python-home")
    bu.set_defaults(fn=cmd_bundle)
    l = sub.add_parser("lsp", help="start the language server (stdio)")
    l.add_argument("-I", "--include", action="append", help="extra directory to search for .pa modules (repeatable)")
    l.set_defaults(fn=cmd_lsp)
    sk = sub.add_parser("skill", help="print or install Pa's AI agent SKILL.md files")
    sk.add_argument("name", nargs="?", default="all",
                    help="skill name: pa-coder | pa-py | py-to-pa | cpp-to-pa | all (default: all)")
    sk.add_argument("--list", action="store_true", help="list bundled skills")
    sk.add_argument("-o", "--output", help="write SKILL.md content to a file instead of stdout")
    sk.add_argument("--install", metavar="TARGET",
                    help="install into an agent skills dir: claude | cursor | codex | copilot | github | antigravity | <dir>")
    sk.add_argument("--global", dest="global_install", action="store_true",
                    help="with --install claude|cursor|codex|copilot|antigravity, install to user home (~/) instead of project")
    sk.set_defaults(fn=cmd_skill)
    sg = sub.add_parser("sig", help="emit a compact one-line-per-symbol signature index for a .pa/.paw file, dir, or module")
    sg.add_argument("target", help=".pa/.paw file path, directory, or module name")
    sg.add_argument("-I", "--include", action="append", help="extra directory to search for modules (repeatable)")
    sg.add_argument("--json", action="store_true", help="emit compact JSON symbol index")
    sg.add_argument("--pai", action="store_true", help="emit compact .pai interface summary with deps and Lstart-Lend ranges")
    sg.add_argument("-o", "--output", default=None, help="write output to file path instead of stdout")
    sg.add_argument("--include-private", action="store_true", help="include _-prefixed private functions")
    sg.add_argument("--native", action="store_true", help="force the zero-Python self-hosted pac_mini backend (default on POSIX)")
    sg.add_argument("--python-backend", action="store_true", help="use the reference Python compiler backend (or set PA_NATIVE=0)")
    sg.set_defaults(fn=cmd_sig)
    ts = sub.add_parser("test", help="discover and run `def test_*()` functions in a .pa file")
    ts.add_argument("file", help="path to .pa test file")
    ts.add_argument("--mode", choices=("dev", "prod", "auto"), default="dev")
    ts.add_argument("--backend", choices=("auto", "fast", "llvm"), default="auto",
                    help="codegen backend: auto (fast in dev on Linux, llvm in prod), fast, or llvm")
    ts.add_argument("-I", "--include", action="append", help="extra directory to search for modules (repeatable)")
    ts.add_argument("--native", action="store_true", help="force the zero-Python self-hosted pac_mini backend (default on POSIX)")
    ts.add_argument("--python-backend", action="store_true", help="disable the self-hosted pac_mini backend")
    ts.set_defaults(fn=cmd_test)
    ini = sub.add_parser("init", help="scaffold a starter Pa project")
    ini.add_argument("dir", nargs="?", default=".", help="target directory (default: current directory)")
    ini.add_argument("--native", action="store_true", help="use the zero-Python self-hosted pac_mini backend (default on POSIX)")
    ini.add_argument("--python-backend", action="store_true", help="use the Python fallback implementation")
    ini.set_defaults(fn=cmd_init)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
