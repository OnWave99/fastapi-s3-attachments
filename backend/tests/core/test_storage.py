import uuid
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core.config import settings
from app.core.storage import Storage, StorageError


def test_put_get_delete_prefix_roundtrip(storage: Storage) -> None:
    prefix = f"test-roundtrip/{uuid.uuid4()}/"
    key = f"{prefix}file.bin"
    data = bytes(range(256)) * 4

    storage.put_object(key, data, "application/octet-stream")
    assert storage.get_object(key) == data

    storage.delete_prefix(prefix)
    assert storage.get_object(key) is None


def test_ensure_bucket_is_idempotent(storage: Storage) -> None:
    storage.ensure_bucket()
    storage.ensure_bucket()

    rules = storage.get_lifecycle_rules()
    assert len(rules) == 1
    rule = rules[0]
    assert rule["Status"] == "Enabled"
    assert rule["Filter"]["Prefix"] == "uploads/"
    assert rule["Expiration"]["Days"] == 1


def test_delete_prefix_raises_when_s3_reports_per_key_errors(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    # delete_objects does not raise for keys it failed to delete; it lists them.
    prefix = f"test-errors/{uuid.uuid4()}/"
    storage.put_object(f"{prefix}a", b"x", "application/octet-stream")

    def fake_delete_objects(**kwargs: Any) -> dict[str, Any]:
        objects = kwargs["Delete"]["Objects"]
        return {"Errors": [{"Key": o["Key"], "Code": "AccessDenied"} for o in objects]}

    monkeypatch.setattr(storage._client, "delete_objects", fake_delete_objects)
    with pytest.raises(StorageError, match="AccessDenied"):
        storage.delete_prefix(prefix)


def test_clients_have_timeouts_and_bounded_retries(storage: Storage) -> None:
    for client in (storage._client, storage._signer):
        config = client.meta.config
        assert config.connect_timeout == 5
        assert config.read_timeout == 30
        # botocore stores max_attempts=3 as 4 attempts in total.
        assert config.retries["total_max_attempts"] == 4
        assert config.retries["mode"] == "standard"


def test_get_object_closes_the_response_body(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = MagicMock()
    body.read.return_value = b"data"
    monkeypatch.setattr(storage._client, "get_object", lambda **_: {"Body": body})
    assert storage.get_object("any") == b"data"
    body.close.assert_called_once()


@pytest.fixture
def scratch_bucket() -> Generator[Storage]:
    """A second, temporary bucket on the real MinIO, as an operator can own one."""
    bucket = Storage(
        bucket=f"test-scratch-{uuid.uuid4().hex[:12]}",
        endpoint_url=settings.S3_ENDPOINT_URL,
        public_endpoint_url=None,
    )
    bucket.ensure_bucket()
    yield bucket
    bucket.delete_bucket()


def test_ensure_bucket_keeps_lifecycle_rules_it_does_not_own(
    scratch_bucket: Storage,
) -> None:
    ours = {
        "ID": "expire-pending-uploads",
        "Filter": {"Prefix": "uploads/"},
        "Status": "Enabled",
        "Expiration": {"Days": 1},
    }
    operators = {
        "ID": "expire-exports",
        "Filter": {"Prefix": "exports/"},
        "Status": "Enabled",
        "Expiration": {"Days": 30},
    }
    scratch_bucket._client.put_bucket_lifecycle_configuration(
        Bucket=scratch_bucket.bucket,
        LifecycleConfiguration={"Rules": [ours, operators]},
    )
    before = {r["ID"] for r in scratch_bucket.get_lifecycle_rules()}
    assert before == {"expire-pending-uploads", "expire-exports"}

    scratch_bucket.ensure_bucket()  # The prestart of the next deploy.

    rules = {r["ID"]: r for r in scratch_bucket.get_lifecycle_rules()}
    assert set(rules) == {"expire-pending-uploads", "expire-exports"}
    assert rules["expire-exports"]["Filter"]["Prefix"] == "exports/"


def test_presign_get_signs_with_public_host_and_given_ttl() -> None:
    storage = Storage(
        bucket="b",
        endpoint_url="http://minio:9000",
        public_endpoint_url="http://files.example.test:9000",
    )
    parts = urlsplit(storage.presign_get("k", "f.pdf", 600))
    assert (parts.scheme, parts.netloc) == ("http", "files.example.test:9000")
    assert parse_qs(parts.query)["X-Amz-Expires"] == ["600"]
    other = urlsplit(storage.presign_get("k", "f.pdf", 42))
    assert parse_qs(other.query)["X-Amz-Expires"] == ["42"]


def test_presign_get_falls_back_to_internal_host_without_public_endpoint() -> None:
    storage = Storage(
        bucket="b", endpoint_url="http://minio:9000", public_endpoint_url=None
    )
    parts = urlsplit(storage.presign_get("k", "f.pdf", 600))
    assert (parts.scheme, parts.netloc) == ("http", "minio:9000")
