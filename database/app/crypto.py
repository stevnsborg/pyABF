"""Envelope encryption for stored documents (GDPR art. 32).

Each document gets its own random 256-bit data key. The file is encrypted with it
(AES-256-GCM), and the data key is encrypted ("wrapped") with the master key and stored
in oa.document.wrapped_key. The object store only ever holds ciphertext.

Deleting a document deletes its wrapped key as well as the object, so copies of the
object left in storage backups can no longer be read.
"""

import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE = 12


class CryptoError(Exception):
    pass


def encrypt_document(plaintext: bytes, master_key: bytes, aad: bytes) -> tuple[bytes, bytes]:
    """Return (ciphertext for storage, wrapped data key for the database).

    `aad` binds both to the document (its storage key), so a ciphertext or key
    copied onto another document does not decrypt.
    """
    data_key = AESGCM.generate_key(bit_length=256)
    n1, n2 = os.urandom(NONCE), os.urandom(NONCE)
    blob = n1 + AESGCM(data_key).encrypt(n1, plaintext, aad)
    wrapped = n2 + AESGCM(master_key).encrypt(n2, data_key, aad)
    return blob, wrapped


def decrypt_document(blob: bytes, wrapped: bytes, master_key: bytes, aad: bytes) -> bytes:
    try:
        data_key = AESGCM(master_key).decrypt(wrapped[:NONCE], wrapped[NONCE:], aad)
        return AESGCM(data_key).decrypt(blob[:NONCE], blob[NONCE:], aad)
    except Exception as e:  # InvalidTag, wrong lengths
        raise CryptoError("document could not be decrypted: wrong key or altered data") from e
