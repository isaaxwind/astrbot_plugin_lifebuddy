"""REFLEC BEAT plus package keys (vendored MIT from dade 0.4.0).

Derived from ``dade.rbplus.cipher`` by Andrew Udvare:
https://github.com/Tatsh/dade

Passphrases are stored obfuscated (each byte minus its index); MD5 of the
recovered passphrase is the BFCodec key. Packages try key 0 then key 1.
"""
from __future__ import annotations

import functools
import hashlib

from ._rb_bfcodec import BFCodec

__all__ = ("BFCodec", "chart_keys")

# Obfuscated key arrays transcribed from the REFLEC BEAT plus executable.
_OBFUSCATED_KEYS = (
    bytes(
        (
            0x4B,
            0x6E,
            0x6C,
            0x5E,
            0x69,
            0x64,
            0x1A,
            0x4B,
            0x5D,
            0x5D,
            0x62,
            0x5A,
            0x57,
            0x35,
            0x57,
            0x52,
            0x64,
            0x0F,
            0x34,
            0x5C,
            0x5E,
            0x0B,
            0x53,
            0x38,
            0x3B,
            0x15,
        )
    ),
    bytes(
        (
            0x4B,
            0x6E,
            0x6C,
            0x5E,
            0x69,
            0x64,
            0x1A,
            0x4B,
            0x5D,
            0x5D,
            0x62,
            0x5A,
            0x57,
            0x35,
            0x57,
            0x52,
            0x64,
            0x5F,
            0x5A,
            0x62,
            0x5F,
            0x19,
        )
    ),
)


def _deobfuscate(obfuscated: bytes) -> bytes:
    return bytes((byte + index) & 0xFF for index, byte in enumerate(obfuscated))


@functools.cache
def chart_keys() -> tuple[bytes, ...]:
    return tuple(
        hashlib.md5(_deobfuscate(raw), usedforsecurity=False).digest()
        for raw in _OBFUSCATED_KEYS
    )
