"""Payload encryption codec: patient data is encrypted before it leaves the worker.

With PAYLOAD_ENCRYPTION_KEY set, every workflow/activity input and result is AES-256-GCM
encrypted by the client and workers, so the Temporal service (and its database, and anyone
reading the UI without the key) never sees clinical text. Without the key, payloads pass
through unchanged (fine for the synthetic kit).

Production note: serve the same codec from a "codec server" so authorized operators can read
payloads in the Temporal UI, and rotate keys with the key-id metadata below.
"""

import base64
import os
from typing import Iterable, List

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from temporalio.api.common.v1 import Payload
from temporalio.converter import PayloadCodec

ENCODING = b"binary/encrypted"
KEY_ID = b"pa-key-1"


class EncryptionCodec(PayloadCodec):
    def __init__(self, key_b64: str) -> None:
        key = base64.b64decode(key_b64)
        if len(key) != 32:
            raise ValueError("PAYLOAD_ENCRYPTION_KEY must be 32 bytes, base64-encoded (run: prior-auth gen-key)")
        self._aes = AESGCM(key)

    async def encode(self, payloads: Iterable[Payload]) -> List[Payload]:
        out = []
        for p in payloads:
            nonce = os.urandom(12)
            data = nonce + self._aes.encrypt(nonce, p.SerializeToString(), None)
            out.append(Payload(metadata={"encoding": ENCODING, "encryption-key-id": KEY_ID}, data=data))
        return out

    async def decode(self, payloads: Iterable[Payload]) -> List[Payload]:
        out = []
        for p in payloads:
            if p.metadata.get("encoding") != ENCODING:
                out.append(p)  # not ours (e.g. written before encryption was turned on)
                continue
            decrypted = self._aes.decrypt(p.data[:12], p.data[12:], None)
            out.append(Payload.FromString(decrypted))
        return out


def generate_key() -> str:
    return base64.b64encode(AESGCM.generate_key(bit_length=256)).decode()
