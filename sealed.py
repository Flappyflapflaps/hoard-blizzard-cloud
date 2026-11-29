#!/usr/bin/env python3
"""
sealed.py -- a "sealed box": a file locked with a key, so it can sit on a public release page and only the holder of the key can open it.

In plain words (29 Nov 2026, build contract section 2): GitHub cannot hand out a private page per person without a click on its
website, so anything private (the deal rules the hourly robot needs, and any other sealed file) is put on the free public release page
inside one of these boxes. The key never goes there: the master key lives in a git-ignored file under tools/data on the owner's PC and as
the GitHub Actions secret HOARD_MASTER_KEY of the public repo.

Format (Python standard library only; HMAC-SHA256 used as a stream cipher plus a separate HMAC-SHA256 tag):

    box   = b"HSB1" + nonce(16 random bytes) + ciphertext + tag(32)
    k_enc = HMAC-SHA256(key, b"enc")      k_mac = HMAC-SHA256(key, b"mac")
    keystream block i (i = 0,1,2,...) = HMAC-SHA256(k_enc, nonce + i.to_bytes(8, "big"))
    ciphertext = plaintext XOR keystream
    tag   = HMAC-SHA256(k_mac, b"HSB1" + nonce + ciphertext)

open() checks the tag (hmac.compare_digest) before anything is decrypted; a wrong key, a changed byte or a short box raises BadBox.
Callers gzip before sealing when the data is big. tests/fixtures/sealed_vectors.json is the cross-language truth (tests/test_sealed.py).
"""
import hashlib
import hmac
import os
import secrets
from pathlib import Path

MAGIC = b"HSB1"
NONCE_LEN = 16
TAG_LEN = 32
BLOCK = 32                                     # one HMAC-SHA256 output per keystream block


class BadBox(ValueError):
    """The box is not one of ours, is cut short, or was sealed with another key or changed since."""


def _h(key, msg):
    return hmac.new(key, msg, hashlib.sha256).digest()


def derive(key, label):
    """A sub-key: HMAC-SHA256(key, label in UTF-8), 32 bytes. derive(K, "rules/v1") locks the rules pack."""
    return _h(bytes(key), str(label).encode("utf-8"))


def _xor(k_enc, nonce, data):
    data = bytes(data)
    n = len(data)
    if not n:
        return b""
    stream = b"".join(_h(k_enc, nonce + i.to_bytes(8, "big")) for i in range((n + BLOCK - 1) // BLOCK))
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream[:n], "big")).to_bytes(n, "big")


def seal(key, data, nonce=None):
    """The box for data under key (bytes). nonce = 16 bytes for a fixed test vector only; normally a fresh random one."""
    key = bytes(key)
    nonce = os.urandom(NONCE_LEN) if nonce is None else bytes(nonce)
    if len(nonce) != NONCE_LEN:
        raise ValueError("nonce must be 16 bytes")
    k_enc, k_mac = _h(key, b"enc"), _h(key, b"mac")
    body = MAGIC + nonce + _xor(k_enc, nonce, data)
    return body + _h(k_mac, body)


def open(key, box):  # noqa: A001 - the contract's name; the builtin open is not used in this module
    """The plain bytes of a box. Raises BadBox on a wrong magic, a short box or a wrong tag (checked before decrypting)."""
    key, box = bytes(key), bytes(box)
    if len(box) < len(MAGIC) + NONCE_LEN + TAG_LEN or box[:len(MAGIC)] != MAGIC:
        raise BadBox("not a sealed box")
    body, tag = box[:-TAG_LEN], box[-TAG_LEN:]
    k_enc, k_mac = _h(key, b"enc"), _h(key, b"mac")
    if not hmac.compare_digest(_h(k_mac, body), tag):
        raise BadBox("wrong key, or the box was changed")
    nonce = body[len(MAGIC):len(MAGIC) + NONCE_LEN]
    return _xor(k_enc, nonce, body[len(MAGIC) + NONCE_LEN:])


def parse_key(text):
    """32 key bytes from 64 hex characters (spaces and line ends around it ignored), or None."""
    t = str(text or "").strip()
    if len(t) != 64:
        return None
    try:
        return bytes.fromhex(t)
    except ValueError:
        return None


def read_master(path):
    """The master key's 32 bytes from its file (64 hex chars), or None when the file is missing or not a key. Never raises."""
    try:
        return parse_key(Path(path).read_text(encoding="ascii", errors="replace"))
    except OSError:
        return None


def make_master(path):
    """Makes the master key file (32 random bytes as 64 hex chars, folder made too) when there is none. Never overwrites a file that is
    there. Returns the key's bytes (the one already there when it is a key; None when a file is there that is not a key)."""
    p = Path(path)
    if p.exists():
        return read_master(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # O_EXCL: never replaces a file made in the meantime
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(key.hex() + "\n")
    return key
