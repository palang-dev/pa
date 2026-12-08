# Releasing Pa

One version number, kept in sync by `tests/test_release.py`:
`pa_lang/__init__.py` (`__version__`, the wheel reads it) = `vscode-pa/package.json` (`version`) = top entry of `CHANGELOG.md`.

## Checklist
1. Update `CHANGELOG.md` (new `## [x.y.z] - date` section) and bump both version strings.
2. `pytest -q`, `python benchmarks/native_cli_bench.py --runs 3`, and `(cd vscode-pa && npm test)` must be green.
3. Build and verify the split PyPI distributions (and optional standalone zero-Python `pac_mini` bundle):
   ```bash
   pip install -e ".[dev,release]"
   rm -rf dist
   python scripts/build_distributions.py --target all-pure --output dist
   python scripts/check_wheel_size.py dist/pa_compiler_core-*.whl --max-mb 5 --forbid-binaries
   twine check dist/*
   # Optional standalone zero-Python POSIX prefix (`bin/pac_mini` + `share/pa/`):
   python scripts/build_standalone_pac.py --output dist/pac-standalone
   (cd vscode-pa && npm ci && npx @vscode/vsce package -o ../dist/pa-lang-x.y.z.vsix)
   ```
4. Dry run on TestPyPI, then a clean-venv smoke test:
   ```bash
   twine upload --repository testpypi dist/*
   python -m venv /tmp/v && /tmp/v/bin/pip install --index-url https://test.pypi.org/simple/ \
        --extra-index-url https://pypi.org/simple/ pa-compiler && /tmp/v/bin/pac doctor
   ```
5. Commit, tag and push: `git tag -a vX.Y.Z -m "Pa X.Y.Z" && git push origin main vX.Y.Z`.
   The `release` workflow then:
   - Builds the pure-Python `pa-compiler-core` (`< 5 MB`, zero binaries) + `pa-compiler` meta-package and VS Code `.vsix`.
   - Builds (or restores from cache) the **trimmed, host-target-only LLVM multicall toolchain** (`scripts/build_llvm_toolchain.py`, single stripped `llvm` binary for `clang` + `lld`, pruned headers, precompiled `runtime_core_{dev,prod}.o`, minimal CRT/sysroot) and compiles the prebuilt self-hosted **`pac_mini`** binary (Linux `manylinux_2_28_x86_64` and macOS `macosx_11_0_arm64`).
   - Packages one `pa-toolchain` `py3-none-<platform>.whl` per OS (covering Python 3.10–3.14+), enforces `scripts/check_wheel_size.py --max-mb 95 --require-toolchain` (PyPI 100 MB cap), runs a zero-`llvmlite` smoke test verifying `pac doctor`, `pac check`, `pac run` (default `--native` fast path + `--mode prod`), `pac build --mode auto`, `pac test`, and `pac sig`, attaches all artifacts to the GitHub Release, and publishes to PyPI via Trusted Publishing (`owner: palang-dev`, `repo: pa`, `workflow: release.yml`, `environment: pypi`).
   - You can also pre-warm/test the LLVM toolchain cache anytime via **Actions → Build Trimmed LLVM Toolchain (`build-toolchain.yml`) → Run workflow**.
6. VS Code Marketplace & Open VSX:
   - **Automated on tag push**: configure GitHub repository secrets `VSCE_PAT` (Azure DevOps Personal Access Token with **Marketplace → Manage** scope for publisher `palang-dev`) and `OVSX_PAT` (Open VSX access token for namespace `palang-dev`). The `vscode-marketplace` job in `release.yml` publishes `dist/pa-lang-X.Y.Z.vsix` to whichever registries have secrets configured and skips unconfigured ones cleanly.
   - **Manual publish** (from `vscode-pa/`):
     ```bash
     npx @vscode/vsce publish --packagePath pa-lang-X.Y.Z.vsix -p "$VSCE_PAT"
     npx ovsx publish pa-lang-X.Y.Z.vsix -p "$OVSX_PAT"
     ```

## Support matrix
Linux x86-64 / ARM64, macOS arm64 / x86-64, Windows x64, CPython 3.10–3.14. Run `pac doctor` to verify bundled LLVM, self-hosted `pac_mini`, `Python.h`, and shared `libpython`.
