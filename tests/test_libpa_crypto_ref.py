"""Differential test: libpa SHA-256 / BLAKE3 / HMAC / HKDF / ChaCha20 / Poly1305 / AEAD (fast backend)
vs independent references (hashlib, hmac, `cryptography`, `blake3`). Inputs are random per run;
the seed is printed on failure (PA_CRYPTO_SEED to replay)."""
from __future__ import annotations

import hashlib
import hmac as pyhmac
import os
import pathlib
import random
import subprocess

import pytest

cryptography = pytest.importorskip("cryptography")
blake3 = pytest.importorskip("blake3")
from cryptography.exceptions import InvalidTag  # noqa: E402
from cryptography.hazmat.primitives import hashes, poly1305  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305  # noqa: E402
from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAC = pathlib.Path(os.environ.get("PA_NATIVE_BIN", ROOT.parent / "pa-core/dist/pac-standalone/bin/pac_mini"))
pytestmark = pytest.mark.skipif(not PAC.exists(), reason="pac_mini (fast backend) not found")

H = lambda b: b.hex() or "-"  # noqa: E731


def _cases(rng: random.Random):
    rb = lambda n: bytes(rng.getrandbits(8) for _ in range(n))  # noqa: E731
    out = []  # (line, expected)
    sha_lens = [0, 1, 55, 56, 57, 63, 64, 65, 119, 120, 127, 128, 129, 1000] + [rng.randrange(0, 400) for _ in range(40)]
    for n in sha_lens:
        d = rb(n)
        out.append((f"sha256 {H(d)}", hashlib.sha256(d).hexdigest()))
    b3_lens = [0, 1, 63, 64, 65, 1023, 1024, 1025, 2047, 2048, 2049, 3072, 4096, 5000, 8192, 8193, 31745] + [
        rng.randrange(0, 6000) for _ in range(25)
    ]
    for n in b3_lens:
        d = rb(n)
        out.append((f"b3 {H(d)}", blake3.blake3(d).hexdigest()))
        k = rb(32)
        out.append((f"b3k {H(k)} {H(d)}", blake3.blake3(d, key=k).hexdigest()))
    for _ in range(40):
        k, d = rb(rng.randrange(0, 150)), rb(rng.randrange(0, 300))
        out.append((f"hmac {H(k)} {H(d)}", pyhmac.new(k, d, hashlib.sha256).hexdigest()))
    for ln in [1, 16, 32, 33, 64, 100, 255, 1000, 8160] + [rng.randrange(1, 500) for _ in range(10)]:
        salt, ikm, info = rb(rng.choice([0, 13, 32])), rb(rng.randrange(1, 80)), rb(rng.randrange(0, 40))
        ref = HKDF(hashes.SHA256(), ln, salt or None, info).derive(ikm)
        out.append((f"hkdf {H(salt)} {H(ikm)} {H(info)} {ln}", ref.hex()))
    for _ in range(60):
        k, n, d = rb(32), rb(12), rb(rng.randrange(0, 300))
        ctr = rng.randrange(0, 2**31)
        ref = Cipher(algorithms.ChaCha20(k, ctr.to_bytes(4, "little") + n), mode=None).encryptor().update(d)
        out.append((f"chacha {H(k)} {H(n)} {ctr} {H(d)}", ref.hex() or "-"))
    polys = [(rb(32), rb(rng.randrange(0, 200))) for _ in range(80)]
    polys += [(b"\xff" * 32, b"\xff" * n) for n in (1, 15, 16, 17, 31, 32, 33, 160)]  # max-value carry paths
    polys += [(b"\x00" * 32, rb(40)), (rb(16) + b"\x00" * 16, b"\x00" * 48)]
    for k, m in polys:
        out.append((f"poly {H(k)} {H(m)}", poly1305.Poly1305.generate_tag(k, m).hex()))
    for _ in range(120):
        k, n = rb(32), rb(12)
        aad, pt = rb(rng.choice([0, 1, 12, 16, 17, 40])), rb(rng.choice([0, 1, 15, 16, 17, 63, 64, 65, 200, rng.randrange(0, 500)]))
        sealed = ChaCha20Poly1305(k).encrypt(n, pt, aad or None)
        out.append((f"seal {H(k)} {H(n)} {H(aad)} {H(pt)}", sealed.hex()))
        out.append((f"open {H(k)} {H(n)} {H(aad)} {H(sealed)}", pt.hex() or "-"))
        bad = bytearray(sealed)
        bad[rng.randrange(len(bad))] ^= 1 << rng.randrange(8)
        with pytest.raises(InvalidTag):
            ChaCha20Poly1305(k).decrypt(n, bytes(bad), aad or None)
        out.append((f"open {H(k)} {H(n)} {H(aad)} {H(bytes(bad))}", "FAIL"))
        out.append((f"open {H(k)} {H(n)} {H(rb(4) + aad)} {H(sealed)}", "FAIL"))  # wrong AAD
    return out


def test_crypto_matches_independent_references(tmp_path):
    seed = int(os.environ.get("PA_CRYPTO_SEED", int.from_bytes(os.urandom(4), "little")))
    cases = _cases(random.Random(seed))
    exe = tmp_path / "drv"
    r = subprocess.run([str(PAC), "build", "--backend", "fast", "--stdlib", str(ROOT / "pa_lang/stdlib"),
                        "-o", str(exe), str(ROOT / "tests/crypto_ref/driver.pa")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    inp = tmp_path / "cases.txt"
    inp.write_text("".join(line + "\n" for line, _ in cases))
    run = subprocess.run([str(exe), str(inp)], capture_output=True, text=True, timeout=300)
    got = run.stdout.splitlines()
    assert len(got) == len(cases), f"seed={seed} rc={run.returncode} got {len(got)}/{len(cases)}\n{run.stderr[-300:]}"
    bad = [(c[0][:60], c[1][:40], g[:40]) for c, g in zip(cases, got) if (g or "-") != c[1]]
    assert not bad, f"seed={seed}: {len(bad)}/{len(cases)} mismatches, first: {bad[:3]}"
