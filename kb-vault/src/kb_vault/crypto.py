"""Passphrase KDF and AES-256-GCM wrapping. The passphrase never touches disk."""

from __future__ import annotations

import os

from argon2.low_level import Type, hash_secret_raw
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

TIME_COST = 2
MEMORY_COST = 65536
PARALLELISM = 1
WRAP_AAD = b"pabr-vault-dek-v1"


def derive_kek(passphrase: str, salt: bytes) -> bytes:
    return hash_secret_raw(
        secret=passphrase.encode("utf-8"),
        salt=salt,
        time_cost=TIME_COST,
        memory_cost=MEMORY_COST,
        parallelism=PARALLELISM,
        hash_len=32,
        type=Type.ID,
    )


def new_dek() -> bytearray:
    return bytearray(os.urandom(32))


def wrap_dek(kek: bytes, dek: bytes) -> tuple[bytes, bytes]:
    nonce = os.urandom(12)
    wrapped = AESGCM(kek).encrypt(nonce, bytes(dek), WRAP_AAD)
    return nonce, wrapped


def unwrap_dek(kek: bytes, nonce: bytes, wrapped: bytes) -> bytearray:
    plain = AESGCM(kek).decrypt(nonce, wrapped, WRAP_AAD)
    if len(plain) != 32:
        raise ValueError("dek-length")
    return bytearray(plain)


def zeroize(buf: bytearray | None) -> None:
    if not buf:
        return
    for index in range(len(buf)):
        buf[index] = 0


def encrypt_blob(dek: bytes, plaintext: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(dek).encrypt(nonce, plaintext, b"pabr-vault-blob-v1")


def decrypt_blob(dek: bytes, packed: bytes) -> bytes:
    if len(packed) < 12 + 16:
        raise ValueError("short-blob")
    nonce, body = packed[:12], packed[12:]
    return AESGCM(dek).decrypt(nonce, body, b"pabr-vault-blob-v1")
