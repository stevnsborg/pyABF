"""Settings read from the environment. Nothing secret has a default."""

import base64
import os
from dataclasses import dataclass, field
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    # Storage: "s3" (SeaweedFS, Garage, any S3-compatible store) or "local" (development, tests).
    storage_backend: str = field(default_factory=lambda: os.environ.get("STORAGE_BACKEND", "s3"))
    local_storage_dir: str = field(default_factory=lambda: os.environ.get("LOCAL_STORAGE_DIR", "./var/documents"))
    s3_endpoint_url: str | None = field(default_factory=lambda: os.environ.get("S3_ENDPOINT_URL"))
    s3_bucket: str = field(default_factory=lambda: os.environ.get("S3_BUCKET", "oa-documents"))
    s3_region: str = field(default_factory=lambda: os.environ.get("S3_REGION", "eu-central-1"))
    s3_access_key: str | None = field(default_factory=lambda: os.environ.get("S3_ACCESS_KEY"))
    s3_secret_key: str | None = field(default_factory=lambda: os.environ.get("S3_SECRET_KEY"))

    # Encryption: base64 of 32 random bytes. Generate with
    #   python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"
    # Keep it in a secret manager, never in the repository or the database.
    master_key_b64: str | None = field(default_factory=lambda: os.environ.get("DOCUMENT_MASTER_KEY"))
    master_key_id: str = field(default_factory=lambda: os.environ.get("DOCUMENT_MASTER_KEY_ID", "k1"))

    max_upload_mb: int = field(default_factory=lambda: int(os.environ.get("MAX_UPLOAD_MB", "25")))
    access_log_retention_days: int = field(
        default_factory=lambda: int(os.environ.get("ACCESS_LOG_RETENTION_DAYS", "730")))

    # Development stand-in for authentication (see app/access.py). Off unless set to 1.
    actor_headers_trusted: bool = field(
        default_factory=lambda: os.environ.get("ACTOR_HEADERS_TRUSTED", "0") == "1")

    @property
    def master_key(self) -> bytes | None:
        if not self.master_key_b64:
            return None
        key = base64.b64decode(self.master_key_b64)
        if len(key) != 32:
            raise ValueError("DOCUMENT_MASTER_KEY must be base64 of exactly 32 bytes")
        return key


@lru_cache
def get_settings() -> Settings:
    return Settings()
