"""Helpers for the attachment API tests."""

import uuid
from datetime import UTC, datetime, tzinfo
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import settings
from app.core.storage import Storage
from app.models import Attachment


def api_create_item(client: TestClient, headers: dict[str, str]) -> str:
    r = client.post(
        f"{settings.API_V1_STR}/items/", headers=headers, json={"title": "with files"}
    )
    assert r.status_code == 200
    item_id: str = r.json()["id"]
    return item_id


def api_presign(
    client: TestClient,
    headers: dict[str, str],
    item_id: str,
    content_type: str = "application/pdf",
    filename: str = "doc.pdf",
) -> Any:
    return client.post(
        f"{settings.API_V1_STR}/items/{item_id}/attachments",
        headers=headers,
        json={"filename": filename, "content_type": content_type},
    )


def upload_to_storage(presigned: dict[str, Any], data: bytes, content_type: str) -> Any:
    return httpx.post(
        presigned["upload_url"],
        data=presigned["fields"],
        files={"file": ("ignored", data, content_type)},
    )


def api_confirm(
    client: TestClient, headers: dict[str, str], item_id: str, aid: str
) -> Any:
    return client.post(
        f"{settings.API_V1_STR}/items/{item_id}/attachments/{aid}/confirm",
        headers=headers,
    )


def presign_and_upload(
    client: TestClient,
    headers: dict[str, str],
    item_id: str,
    data: bytes,
    declared: str,
    filename: str = "doc.pdf",
) -> str:
    presigned = api_presign(
        client, headers, item_id, content_type=declared, filename=filename
    ).json()
    up = upload_to_storage(presigned, data, declared)
    assert up.status_code in (200, 201, 204), up.text
    aid: str = presigned["attachment_id"]
    return aid


def api_list(client: TestClient, headers: dict[str, str], item_id: str) -> Any:
    return client.get(
        f"{settings.API_V1_STR}/items/{item_id}/attachments", headers=headers
    )


def upload_and_confirm(
    client: TestClient,
    headers: dict[str, str],
    item_id: str,
    data: bytes,
    declared: str,
    filename: str = "doc.pdf",
) -> str:
    aid = presign_and_upload(client, headers, item_id, data, declared, filename)
    assert api_confirm(client, headers, item_id, aid).status_code == 200
    return aid


def stored_keys(storage: Storage, prefix: str) -> list[str]:
    pages = storage._client.get_paginator("list_objects_v2").paginate(
        Bucket=storage.bucket, Prefix=prefix
    )
    return [o["Key"] for page in pages for o in page.get("Contents", [])]


def api_delete(
    client: TestClient, headers: dict[str, str], item_id: str, aid: str
) -> Any:
    return client.delete(
        f"{settings.API_V1_STR}/items/{item_id}/attachments/{aid}", headers=headers
    )


def attachment_rows(db: Session, item_id: str) -> list[Attachment]:
    db.expire_all()
    return list(
        db.exec(
            select(Attachment).where(Attachment.item_id == uuid.UUID(item_id))
        ).all()
    )


class Clock(datetime):
    """Stands in for `datetime` inside the attachments service: `now` is frozen
    at `current`, which a test moves explicitly."""

    current: datetime = datetime.now(UTC)

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
        return cls.current
