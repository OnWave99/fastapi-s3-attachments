"""S3-compatible object storage. This is the only module that imports boto3."""

from functools import lru_cache
from typing import Any
from urllib.parse import quote

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

from app.core.config import settings

LIFECYCLE_UPLOADS_PREFIX = "uploads/"
_DELETE_BATCH = 1000


class StorageError(Exception):
    """S3 accepted the request but reports that a part of it failed."""


def _make_client(endpoint_url: str) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=settings.S3_ACCESS_KEY,
        aws_secret_access_key=settings.S3_SECRET_KEY,
        region_name=settings.S3_REGION,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            # Fail fast if S3 is not available. Do not block the request.
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def _is_not_found(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") in {
        "404",
        "NoSuchKey",
        "NoSuchBucket",
        "NotFound",
    }


class Storage:
    def __init__(
        self, *, bucket: str, endpoint_url: str, public_endpoint_url: str | None
    ) -> None:
        self.bucket = bucket
        # The internal client does the operations. The public client only signs URLs for clients.
        self._client = _make_client(endpoint_url)
        self._signer = (
            _make_client(public_endpoint_url) if public_endpoint_url else self._client
        )

    def presign_post(
        self, key: str, content_type: str, max_bytes: int, expires_in: int
    ) -> dict[str, Any]:
        """Return `{url, fields}` for a multipart POST upload from a browser."""
        result: dict[str, Any] = self._signer.generate_presigned_post(
            Bucket=self.bucket,
            Key=key,
            Fields={"Content-Type": content_type},
            Conditions=[
                ["content-length-range", 1, max_bytes],
                {"Content-Type": content_type},
            ],
            ExpiresIn=expires_in,
        )
        return result

    def presign_get(self, key: str, filename: str, expires_in: int) -> str:
        # An ASCII name for old clients and an RFC 5987 UTF-8 name. Quotes,
        # backslashes and control characters cannot get into the header.
        ascii_name = "".join(
            c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in filename
        )
        disposition = f'attachment; filename="{ascii_name}"'
        if ascii_name != filename:
            disposition += f"; filename*=UTF-8''{quote(filename, safe='')}"
        url: str = self._signer.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentDisposition": disposition,
            },
            ExpiresIn=expires_in,
        )
        return url

    def get_object(self, key: str) -> bytes | None:
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as e:
            if _is_not_found(e):
                return None
            raise
        body = response["Body"]
        try:
            data: bytes = body.read()
        finally:
            body.close()
        return data

    def put_object(self, key: str, data: bytes, content_type: str) -> None:
        self._client.put_object(
            Bucket=self.bucket, Key=key, Body=data, ContentType=content_type
        )

    def delete_object(self, key: str) -> None:
        self._client.delete_object(Bucket=self.bucket, Key=key)

    def delete_prefix(self, prefix: str) -> None:
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            keys = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
            for i in range(0, len(keys), _DELETE_BATCH):
                result = self._client.delete_objects(
                    Bucket=self.bucket,
                    Delete={"Objects": keys[i : i + _DELETE_BATCH], "Quiet": True},
                )
                # S3 reports per-key failures in the body, not as an exception.
                errors = result.get("Errors", [])
                if errors:
                    failed = ", ".join(f"{e['Key']} ({e['Code']})" for e in errors)
                    raise StorageError(f"could not delete: {failed}")

    def ensure_bucket(self) -> None:
        """Create the bucket and the `uploads/` expiry rule. Safe to call more than once."""
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except ClientError as e:
            if not _is_not_found(e):
                raise
            kwargs: dict[str, Any] = {"Bucket": self.bucket}
            if settings.S3_REGION != "us-east-1":
                kwargs["CreateBucketConfiguration"] = {
                    "LocationConstraint": settings.S3_REGION
                }
            try:
                self._client.create_bucket(**kwargs)
            except ClientError as create_error:
                code = create_error.response.get("Error", {}).get("Code")
                if code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                    raise
        ours = {
            "ID": "expire-pending-uploads",
            "Filter": {"Prefix": LIFECYCLE_UPLOADS_PREFIX},
            "Status": "Enabled",
            "Expiration": {"Days": 1},
        }
        # PUT replaces all of the configuration. Keep the rules of other owners.
        try:
            existing = self.get_lifecycle_rules()
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            if code != "NoSuchLifecycleConfiguration":
                raise
            existing = []
        others = [r for r in existing if r.get("ID") != ours["ID"]]
        self._client.put_bucket_lifecycle_configuration(
            Bucket=self.bucket,
            LifecycleConfiguration={"Rules": [*others, ours]},
        )

    def get_lifecycle_rules(self) -> list[dict[str, Any]]:
        """Return the lifecycle rules of the bucket."""
        response = self._client.get_bucket_lifecycle_configuration(Bucket=self.bucket)
        return list(response["Rules"])

    def delete_bucket(self) -> None:
        """Empty and delete the bucket. Test teardown uses this."""
        self.delete_prefix("")
        self._client.delete_bucket(Bucket=self.bucket)


@lru_cache
def get_storage() -> Storage:
    return Storage(
        bucket=settings.S3_BUCKET,
        endpoint_url=settings.S3_ENDPOINT_URL,
        public_endpoint_url=settings.S3_PUBLIC_ENDPOINT_URL,
    )
