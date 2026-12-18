"""Standard Notes protocol 004 encryption, implemented from the official client's source.

Only what a journal sync needs: derive the account's root key from the password, decrypt the
account's items keys with it, and encrypt/decrypt notes and tags with an items key. Every item is
encrypted on this Mac; Standard Notes' server only ever sees ciphertext.

Format of an encrypted string:  004:<nonce hex>:<ciphertext b64>:<authenticated data b64>:<additional b64>
Cipher: XChaCha20-Poly1305 (libsodium), key = hex, nonce = 24 random bytes, AAD = the authenticated
data string (base64 of compact JSON with sorted top-level keys). Key derivation: Argon2id, 64 MiB,
5 passes, 64-byte output split into master key (decrypts items keys) and server password (login).
Reference: github.com/standardnotes/app packages/encryption/src/Domain/Operator/004.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass

import nacl.bindings as sodium
import nacl.pwhash

VERSION = "004"
ARGON_OPS = 5
ARGON_MEM = 67_108_864
ARGON_OUT = 64
EMPTY_ADDITIONAL = "e30="  # base64("{}")


class SNCryptoError(ValueError):
    pass


@dataclass(frozen=True)
class RootKey:
    master_key: str  # hex; decrypts the account's items keys
    server_password: str  # hex; proves the password at login, never stored


def salt_for(identifier: str, pw_nonce: str) -> str:
    return hashlib.sha256(f"{identifier}:{pw_nonce}".encode()).hexdigest()[:32]


def derive_root_key(password: str, identifier: str, pw_nonce: str) -> RootKey:
    raw = nacl.pwhash.argon2id.kdf(ARGON_OUT, password.encode("utf-8"), bytes.fromhex(salt_for(identifier, pw_nonce)),
                                   opslimit=ARGON_OPS, memlimit=ARGON_MEM)
    h = raw.hex()
    return RootKey(master_key=h[:64], server_password=h[64:])


def random_hex(bits: int) -> str:
    return os.urandom(bits // 8).hex()


def _js_json(obj) -> str:
    """JSON.stringify output: compact, unicode kept as-is."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def consistent_b64(obj: dict) -> str:
    """CreateConsistentBase64JsonPayload: drop null top-level values, sort top-level keys, base64."""
    clean = {k: obj[k] for k in sorted(obj) if obj[k] is not None}
    return base64.b64encode(_js_json(clean).encode("utf-8")).decode()


def _b64json(s: str) -> dict:
    try:
        v = json.loads(base64.b64decode(s, validate=True).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise SNCryptoError("malformed authenticated data") from exc
    if not isinstance(v, dict):
        raise SNCryptoError("malformed authenticated data")
    return v


def encrypt_string(plaintext: str, key_hex: str, authenticated_data: str, additional_data: str = EMPTY_ADDITIONAL) -> str:
    nonce = os.urandom(24)
    ct = sodium.crypto_aead_xchacha20poly1305_ietf_encrypt(plaintext.encode("utf-8"), authenticated_data.encode("utf-8"),
                                                          nonce, bytes.fromhex(key_hex))
    return ":".join([VERSION, nonce.hex(), base64.b64encode(ct).decode(), authenticated_data, additional_data])


def _components(s: str) -> list[str]:
    parts = (s or "").split(":")
    if len(parts) < 4 or parts[0] != VERSION:
        raise SNCryptoError("not a protocol 004 string (older or unknown encryption version)")
    if len(parts[1]) != 48:
        raise SNCryptoError("bad nonce")
    return parts


def _expected_ad(raw_ad: str, item: dict) -> str:
    """GenerateDecryptedParameters: the AAD is rebuilt from the item's own fields, so a server can't
    move ciphertext between items or vaults without decryption failing."""
    base = _b64json(raw_ad)
    uuid = str(item.get("uuid", ""))
    raw_u = str(base.get("u", ""))
    override = {"u": uuid.upper() if any(c.isupper() for c in raw_u) else uuid, "v": item.get("version") or VERSION,
                "ksi": item.get("key_system_identifier"), "svu": item.get("shared_vault_uuid")}
    merged = dict(base)
    for k, v in override.items():
        if v is None:
            merged.pop(k, None)
        else:
            merged[k] = v
    return consistent_b64(merged)


def _decrypt(s: str, key_hex: str, item: dict) -> str:
    parts = _components(s)
    ad = _expected_ad(parts[3], item)
    try:
        pt = sodium.crypto_aead_xchacha20poly1305_ietf_decrypt(base64.b64decode(parts[2]), ad.encode("utf-8"),
                                                              bytes.fromhex(parts[1]), bytes.fromhex(key_hex))
    except Exception as exc:  # noqa: BLE001 - libsodium raises CryptoError on any mismatch
        raise SNCryptoError("decryption failed (wrong key or tampered item)") from exc
    return pt.decode("utf-8")


def decrypt_item(item: dict, key_hex: str) -> dict:
    """Decrypt an item's content with an items key (notes, tags) or the master key (items keys)."""
    if item.get("version", VERSION) != VERSION:
        raise SNCryptoError("item uses an older encryption version; open it once in Standard Notes to upgrade")
    content_key = _decrypt(item.get("enc_item_key", ""), key_hex, item)
    content = json.loads(_decrypt(item.get("content", ""), content_key, item))
    if not isinstance(content, dict):
        raise SNCryptoError("item content is not an object")
    return content


def encrypt_item(uuid: str, content_type: str, content: dict, key_hex: str, items_key_uuid: str | None,
                 key_params: dict | None = None) -> dict:
    """Encrypt with a fresh per-item key. key_params is set only when encrypting with the root key
    (items keys); then it becomes part of the authenticated data, as in the official client."""
    ad_obj: dict = {"u": uuid, "v": VERSION}
    if key_params is not None:
        ad_obj["kp"] = key_params
    ad = consistent_b64(ad_obj)
    content_key = random_hex(256)
    return {
        "uuid": uuid, "content_type": content_type, "version": VERSION,
        "items_key_id": items_key_uuid,
        "enc_item_key": encrypt_string(content_key, key_hex, ad),
        "content": encrypt_string(_js_json(content), content_key, ad),
    }
