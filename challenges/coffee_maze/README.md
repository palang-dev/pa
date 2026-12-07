# Pa Coffee Maze CrackMe

> **Status: SOLVED** in ~3 hours by `@techstone001`! See the verified writeup in [Issue #1](https://github.com/palang-dev/pa/issues/1). The $20 coffee prize has been claimed, and the source & binaries remain live if you want to solve it for fun (no spoilers below).

An open-source, zero-dependency **white-box native CrackMe / CTF puzzle** built in **[Pa](https://palang.dev)** (`palang`) — a Python-syntax AOT systems language compiled via LLVM `-O2`.

Full source ([`challenge.pa`](./challenge.pa)) is public from minute zero (Kerckhoffs's principle): audit the standard Python-compatible AST directly (`python3 -c "import ast; ast.parse(open('challenge.pa').read())"` passes cleanly), compile it locally in a few seconds, or ignore `challenge.pa` and run a blind binary RE challenge on the stripped executables.

---

## Quick Start

### Option A — Run Prebuilt Binary

Download `coffee_maze-linux-x86_64` or `coffee_maze-macos-arm64` from the release page, verify `SHA256SUMS`, and run:

```bash
chmod +x coffee_maze-linux-x86_64
./coffee_maze-linux-x86_64 --help
```

### Option B — Compile From Source (`challenge.pa`)

```bash
pip install pa-compiler
pac build --mode prod challenge.pa -o coffee_maze
strip coffee_maze
./coffee_maze --help
```

---

## How the Vault Works

1. **4 independent offline puzzles (`--p1`..`--p4`)** — inspect the puzzle data directly via:
   ```bash
   ./coffee_maze --diag      # P1 telemetry samples (2880 integers)
   ./coffee_maze --p2-spec   # P2 digest target & domain
   ./coffee_maze --p3-spec   # P3 state-machine output target
   ./coffee_maze --p4-spec   # P4 36-weight modular sum target
   ```
2. **Master seed & 6-layer × 6-slot, 16 MB DRAM-bound serial maze (~6s/try):**
   - `K0 = blake3("pa-coffee-maze-v2|" + p1 + "|" + p2 + "|" + p3 + "|" + p4)`
   - Each layer executes 14.5M strictly serial, data-dependent read-modify-write steps over a 16 MB workspace, re-hashes with BLAKE3, and mixes a uniform pseudorandom 32-byte slot mask.
   - Single-layer timeout (`> 15.0s`, generous headroom for slow/VM/QEMU hosts) trips the fuse, physically wipes sensitive buffers via `zeroize(mut(...))`, and resets to Layer 1.
3. **Authenticated decryption + deterministic decoy + self-verification:**
   - Ciphertext uses BLAKE3-CTR + a 256-bit keyed BLAKE3 MAC checked with constant-time `ct_eq()`.
   - Wrong inputs never print an error — they still run the full ~6 seconds and output a deterministic, plausible decoy `WINNER:PA2026-XXXX-XXXX` code.
   - **How to know you got the real code (not a decoy):** the process exits with **`0`** on authentic MAC match and **`2`** on a decoy path (`echo $?`).
   - **Solvability commitment (148+ bits of entropy):**
     ```text
     SHA-256("pa-coffee-maze-v1-commit|<p1>|<p2>|<p3>|<p4>|WINNER:PA2026-<XXXX-XXXX>")
     = 1469569682aca242c027346aaa918cfa108e1c964bca99f9f9a6bb6661d52c66
     ```

Unlock once you have all 4 answers:

```bash
./coffee_maze --p1 <6-digits> --p2 <9-digit-int> --p3 <16-hex-u64> --p4 <9-hex-mask>
echo "exit=$?"   # 0 = authentic unlock, 2 = decoy
```

---

## Hints

**Day 0 Starter Hints (so you can crack & verify P2 and P3 immediately):**
- **`--p2`**: 200M iterations of `p2_digest(x)` will crawl in pure Python, but a 15-line solver in Pa (`for c in parallel(200):`) — or C/Rust — finishes in ~3 seconds.
- **`--p3`**: Don't try to brute-force `2^64` — every single operation in `p3_forward(x)` is invertible mod `2^64`, so you can step the 24 rounds backwards directly.
- **`--p1` & `--p4`**: Zero hints for the first 24 hours. If still unsolved after 24 hours, hints for both will be posted in the [official scoreboard issue](https://github.com/palang-dev/pa/issues/1).

---

## Rules & Prize

- **Prize:** First person to post the real `WINNER:PA2026-...` claim code + a short writeup wins a **$20 coffee** (local coffee gift card or GitHub Sponsors).
- **How to submit & claim:** Post your code + writeup in the [official submissions & writeups thread (Issue #1)](https://github.com/palang-dev/pa/issues/1) (or the launch thread — earliest valid timestamp wins), and include your GitHub handle or email **`hi@palang.dev`** after posting to claim.
- Only the authentic MAC-verified claim code (`exit 0`, matching the commitment above) is valid.
