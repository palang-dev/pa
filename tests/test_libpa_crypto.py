"""libpa.crypto: ChaCha20-Poly1305, HKDF-SHA256, ct_eq vs RFC vectors / reference implementations."""
from __future__ import annotations

import hashlib

import pytest
import hmac as pyhmac

from tests.test_libpa_stdlib import _build_and_run

KEY = bytes(range(0x80, 0xA0))
NONCE = bytes.fromhex("070000004041424344454647")
AAD = bytes.fromhex("50515253c0c1c2c3c4c5c6c7")
PT = (
    b"Ladies and Gentlemen of the class of '99: If I could offer you "
    b"only one tip for the future, sunscreen would be it."
)


def _vec(name: str, b: bytes) -> str:
    return f"{name} = [u8({x}) for x in []]" if not b else f"{name} = b\"" + "".join(f"\\x{x:02x}" for x in b) + "\""


@pytest.mark.parametrize("mode", ["dev", "prod"])
def test_aead_rfc8439_and_hkdf(tmp_path, mode):
    src = f"""
    from libpa.crypto import aead_seal, aead_open, aead_verify, poly1305, hkdf_sha256, hmac_sha256, ct_eq, random_bytes
    from libpa.bytes import bytes_to_hex

    def hx(v) -> String:
        return bytes_to_hex(v)

    def main() -> int:
        {_vec("key", KEY)}
        {_vec("nonce", NONCE)}
        {_vec("aad", AAD)}
        {_vec("pt", PT)}
        sealed = aead_seal(key, nonce, aad, pt)
        h_ = hx(sealed)
        print(h_)
        back = aead_open(key, nonce, aad, sealed)
        h_ = hx(back)
        print(h_)
        print(aead_verify(key, nonce, aad, sealed))
        bad = aead_seal(key, nonce, aad, pt)
        bad[3] = u8(int(bad[3]) ^ 1)
        print(aead_verify(key, nonce, aad, bad))
        empty = aead_seal(key, nonce, aad, b"")
        h_ = hx(empty)
        print(h_)
        print(aead_verify(key, nonce, aad, empty))
        # RFC 8439 2.5.2 Poly1305
        {_vec("pk", bytes.fromhex("85d6be7857556d337f4452fe42d506a80103808afb0db2fd4abff6af4149f51b"))}
        h_ = hx(poly1305(pk, b"Cryptographic Forum Research Group"))
        print(h_)
        h_ = hx(hmac_sha256(b"key", b"The quick brown fox jumps over the lazy dog"))
        print(h_)
        h_ = hx(hkdf_sha256(b"salt", b"input key material", b"ctx", 42))
        print(h_)
        print(ct_eq(b"abcd", b"abcd"))
        print(ct_eq(b"abcd", b"abce"))
        print(ct_eq(b"abcd", b"abc"))
        print(len(random_bytes(32)))
        return 0
    """
    _, r = _build_and_run(tmp_path, src, mode=mode)
    L = r.stdout.strip().splitlines()
    # RFC 8439 section 2.8.2 expected ciphertext+tag
    rfc = (
        "d31a8d34648e60db7b86afbc53ef7ec2a4aded51296e08fea9e2b5a736ee62d6"
        "3dbea45e8ca9671282fafb69da92728b1a71de0a9e060b2905d6a5b67ecd3b36"
        "92ddbd7f2d778b8c9803aee328091b58fab324e4fad675945585808b4831d7bc"
        "3ff4def08e4b7a9de576d26586cec64b6116" "1ae10b594f09e26a7e902ecbd0600691"
    )
    assert L[0] == rfc
    assert L[1] == PT.hex()
    assert L[2] == "True"
    assert L[3] == "False"
    assert len(L[4]) == 32 and L[5] == "True"
    assert L[6] == "a8061dc1305136c6c22b8baf0c0127a9"
    assert L[7] == pyhmac.new(b"key", b"The quick brown fox jumps over the lazy dog", hashlib.sha256).hexdigest()
    prk = pyhmac.new(b"salt", b"input key material", hashlib.sha256).digest()
    t1 = pyhmac.new(prk, b"ctx\x01", hashlib.sha256).digest()
    t2 = pyhmac.new(prk, t1 + b"ctx\x02", hashlib.sha256).digest()
    assert L[8] == (t1 + t2)[:42].hex()
    assert L[9:13] == ["True", "False", "False", "32"]
