"""Storage backends and encryption, without a database. S3 is tested against moto."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("cryptography")
from app.crypto import CryptoError, decrypt_document, encrypt_document  # noqa: E402
from app.storage import LocalStorage, StorageNotFound, storage_key  # noqa: E402


def test_encryption_round_trip_and_binding():
    key = os.urandom(32)
    blob, wrapped = encrypt_document(b"%PDF-1.4 hello", key, b"assoc/1/aa")
    assert b"hello" not in blob
    assert decrypt_document(blob, wrapped, key, b"assoc/1/aa") == b"%PDF-1.4 hello"
    with pytest.raises(CryptoError):
        decrypt_document(blob, wrapped, os.urandom(32), b"assoc/1/aa")     # wrong master key
    with pytest.raises(CryptoError):
        decrypt_document(blob, wrapped, key, b"assoc/2/aa")                # moved to another document
    tampered = blob[:-1] + bytes([blob[-1] ^ 1])
    with pytest.raises(CryptoError):
        decrypt_document(tampered, wrapped, key, b"assoc/1/aa")


def test_local_storage(tmp_path):
    st = LocalStorage(str(tmp_path))
    st.put("assoc/1/abc", b"data")
    assert st.get("assoc/1/abc") == b"data"
    st.delete("assoc/1/abc")
    with pytest.raises(StorageNotFound):
        st.get("assoc/1/abc")
    with pytest.raises(ValueError):
        st.put("../escape", b"x")
    assert storage_key(3, "f" * 64) == "assoc/3/" + "f" * 64


def test_s3_storage_with_moto():
    moto = pytest.importorskip("moto")
    boto3 = pytest.importorskip("boto3")
    from app.config import Settings
    from app.storage import S3Storage

    with moto.mock_aws():
        s = Settings(s3_bucket="oa-test", s3_region="eu-central-1", s3_access_key="test", s3_secret_key="test")
        client = boto3.client("s3", region_name="us-east-1")
        st = S3Storage(s, client=client)
        st.ensure_bucket()
        st.ensure_bucket()                      # idempotent
        st.put("assoc/1/abc", b"ciphertext")
        assert st.get("assoc/1/abc") == b"ciphertext"
        st.delete("assoc/1/abc")
        with pytest.raises(StorageNotFound):
            st.get("assoc/1/abc")


def test_own_contact_details_are_not_personal_data():
    from app.pdf import detect_personal_data
    text = "E/F Lindely · bestyrelsen@lindely.dk · Tlf. 86 12 34 56\nKontakt: mette@example.dk, tlf. 20 30 40 50"
    _, found = detect_personal_data(text)
    assert found == {"email": 2, "phone": 2}
    _, found = detect_personal_data(text, ("Bestyrelsen@Lindely.dk", "+45 86123456"))
    assert found == {"email": 1, "phone": 1}
