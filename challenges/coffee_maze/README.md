# Pa Coffee Maze CrackMe

An open-source, zero-dependency native CrackMe built in **[Pa](https://palang.dev)** (`palang`) — a Python-syntax AOT systems language compiled via LLVM `-O2`.

Full source ([`challenge.pa`](./challenge.pa)) is public from minute zero (Kerckhoffs's principle): audit the standard Python-compatible AST yourself, run a prebuilt binary from GitHub Releases, or compile it locally in under a second.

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
   - Single-layer timeout (`> 6.0s`) trips the fuse, physically wipes sensitive buffers via `zeroize(mut(...))`, and resets to Layer 1.
3. **Authenticated decryption + deterministic decoy:**
   - Ciphertext uses BLAKE3-CTR + a 256-bit keyed BLAKE3 MAC checked with constant-time `ct_eq()`.
   - Wrong inputs never print an error — they still run the full ~6 seconds and output a deterministic, plausible decoy `WINNER:PA2026-XXXX-XXXX` code.

Unlock once you have all 4 answers:

```bash
./coffee_maze --p1 <6-digits> --p2 <9-digit-int> --p3 <16-hex-u64> --p4 <9-hex-mask>
```

---

## Hints

**Day 0 Starter Hints (so you can crack & verify P2 and P3 immediately):**
- **`--p2`**: 200M iterations of `p2_digest(x)` will crawl in pure Python, but a 15-line native solver using Pa's `for c in parallel(200):` finishes in ~3 seconds.
- **`--p3`**: Don't try to brute-force `2^64` — every single operation in `p3_forward(x)` is invertible mod `2^64`, so you can step the 24 rounds backwards directly.
- **`--p1` & `--p4`**: Zero hints for the first 24 hours. If still unsolved after 24 hours, hints for both will be posted in the [official scoreboard issue](https://github.com/palang-dev/pa/issues/1).

---

## Rules & Prize

- **Prize:** First person to post the real `WINNER:PA2026-...` claim code + a short writeup wins a **$20 coffee** (local coffee gift card / GitHub Sponsors / USDC).
- **How to submit & claim:** Post your code + writeup in the [official submissions & writeups thread (Issue #1)](https://github.com/palang-dev/pa/issues/1) (or the launch thread — earliest valid timestamp wins), and include your GitHub handle / wallet or email **`hi@palang.dev`** after posting to claim.
- Only the authentic MAC-verified claim code is valid; decoy codes generated from wrong paths will not pass verification.
