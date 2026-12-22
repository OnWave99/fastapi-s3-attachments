import logging
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from botocore.exceptions import EndpointConnectionError
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app.api.deps import get_db
from app.core.config import settings
from app.core.db import engine
from app.core.storage import Storage, get_storage
from app.main import app
from app.models import Attachment, Item, User
from tests.utils.attachments import (
    api_confirm,
    api_create_item,
    api_delete,
    api_list,
    api_presign,
    attachment_rows,
    presign_and_upload,
    upload_and_confirm,
)
from tests.utils.files import (
    make_executable,
    make_jpeg,
    make_pdf,
)
from tests.utils.user import authentication_token_from_email
from tests.utils.utils import random_email


class _FailingStorage:
    """Uses the real storage, but every delete raises an error."""

    def __init__(self, real: Storage) -> None:
        self._real = real

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def delete_object(self, key: str) -> None:
        raise RuntimeError("boom")

    def delete_prefix(self, prefix: str) -> None:
        raise RuntimeError("boom")


class _FaultyStorage:
    """Real storage, but the selected operations fail as if S3 is not available."""

    def __init__(
        self, real: Storage, *, fail_get: bool = False, fail_put_suffix: str = ""
    ) -> None:
        self._real = real
        self._fail_get = fail_get
        self._fail_put_suffix = fail_put_suffix

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def get_object(self, key: str) -> bytes | None:
        if self._fail_get:
            raise EndpointConnectionError(endpoint_url=settings.S3_ENDPOINT_URL)
        return self._real.get_object(key)

    def put_object(self, key: str, data: bytes, content_type: str) -> None:
        if self._fail_put_suffix and key.endswith(self._fail_put_suffix):
            raise EndpointConnectionError(endpoint_url=settings.S3_ENDPOINT_URL)
        self._real.put_object(key, data, content_type)


class _SessionThatCannotMarkReady(Session):
    """A DB session whose commit fails (like a dropped connection) when it would
    make an attachment ready."""

    def commit(self) -> None:
        if any(isinstance(o, Attachment) and o.status == "ready" for o in self.dirty):
            self.rollback()
            raise OperationalError(
                "COMMIT", None, Exception("server closed the connection")
            )
        super().commit()


def _db_that_cannot_mark_ready() -> Generator[Session]:
    with _SessionThatCannotMarkReady(engine) as session:
        yield session


def test_storage_failure_on_delete_is_logged_not_propagated(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
    caplog: pytest.LogCaptureFixture,
) -> None:

    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    aid = upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf")
    second_item = api_create_item(client, h)
    upload_and_confirm(client, h, second_item, make_pdf(), "application/pdf")

    app.dependency_overrides[get_storage] = lambda: _FailingStorage(storage)
    try:
        with caplog.at_level(logging.ERROR):
            r1 = api_delete(client, h, item_id, aid)
            r2 = client.delete(f"{settings.API_V1_STR}/items/{item_id}", headers=h)
            r3 = client.delete(f"{settings.API_V1_STR}/items/{second_item}", headers=h)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert r1.status_code == r2.status_code == r3.status_code == 200
    db.expire_all()
    assert db.get(Attachment, uuid.UUID(aid)) is None
    assert db.get(Item, uuid.UUID(item_id)) is None
    messages = [rec.getMessage() for rec in caplog.records]
    assert any(aid in m for m in messages)
    assert any(item_id in m for m in messages)
    assert any(second_item in m for m in messages)


def test_confirm_is_committed_even_if_upload_cleanup_fails(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    aid = presign_and_upload(client, h, item_id, make_pdf(), "application/pdf")

    app.dependency_overrides[get_storage] = lambda: _FailingStorage(storage)
    try:
        with caplog.at_level(logging.ERROR):
            r = api_confirm(client, h, item_id, aid)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert r.status_code == 200
    assert r.json()["status"] == "ready"
    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None and row.status == "ready"
    assert any(aid in rec.getMessage() for rec in caplog.records)


def test_rejected_confirm_stays_422_if_upload_cleanup_fails(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    aid = presign_and_upload(client, h, item_id, make_executable(), "image/png")

    app.dependency_overrides[get_storage] = lambda: _FailingStorage(storage)
    try:
        with caplog.at_level(logging.ERROR):
            r = api_confirm(client, h, item_id, aid)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert r.status_code == 422
    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None and row.status == "rejected"
    assert any(aid in rec.getMessage() for rec in caplog.records)


def test_presign_succeeds_if_stale_upload_cleanup_fails(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    stale = api_presign(client, h, item_id).json()["attachment_id"]
    row = db.get(Attachment, uuid.UUID(stale))
    assert row is not None
    row.created_at = datetime.now(UTC) - timedelta(hours=1, minutes=1)
    db.add(row)
    db.commit()

    app.dependency_overrides[get_storage] = lambda: _FailingStorage(storage)
    try:
        with caplog.at_level(logging.ERROR):
            r = api_presign(client, h, item_id)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert r.status_code == 200
    db.expire_all()
    assert db.get(Attachment, uuid.UUID(stale)) is None
    assert any(stale in rec.getMessage() for rec in caplog.records)


def test_confirm_during_a_storage_outage_fails_and_can_be_retried(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    pdf = make_pdf()
    aid = presign_and_upload(lenient_client, h, item_id, pdf, "application/pdf")

    app.dependency_overrides[get_storage] = lambda: _FaultyStorage(
        storage, fail_get=True
    )
    try:
        r = api_confirm(lenient_client, h, item_id, aid)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert 500 <= r.status_code < 600
    [row] = attachment_rows(db, item_id)
    assert (row.status, row.rejection_reason) == ("pending", None)
    assert storage.get_object(f"uploads/{aid}") == pdf

    retry = api_confirm(lenient_client, h, item_id, aid)
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "ready"


def test_confirm_that_cannot_store_the_thumbnail_is_not_half_ready(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    jpeg = make_jpeg(300, 200)
    aid = presign_and_upload(lenient_client, h, item_id, jpeg, "image/jpeg", "p.jpg")

    app.dependency_overrides[get_storage] = lambda: _FaultyStorage(
        storage, fail_put_suffix="/thumb.webp"
    )
    try:
        r = api_confirm(lenient_client, h, item_id, aid)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert 500 <= r.status_code < 600
    [row] = attachment_rows(db, item_id)
    assert (row.status, row.has_thumbnail) == ("pending", False)
    assert api_list(lenient_client, h, item_id).json() == {"data": [], "count": 0}
    assert storage.get_object(f"uploads/{aid}") == jpeg

    assert api_confirm(lenient_client, h, item_id, aid).status_code == 200
    entry = api_list(lenient_client, h, item_id).json()["data"][0]
    assert entry["thumbnail_url"] is not None
    assert httpx.get(entry["thumbnail_url"]).status_code == 200


def test_confirm_whose_commit_fails_keeps_the_upload_for_a_retry(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    pdf = make_pdf()
    aid = presign_and_upload(lenient_client, h, item_id, pdf, "application/pdf")

    app.dependency_overrides[get_db] = _db_that_cannot_mark_ready
    try:
        r = api_confirm(lenient_client, h, item_id, aid)
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert 500 <= r.status_code < 600
    assert [a.status for a in attachment_rows(db, item_id)] == ["pending"]
    assert storage.get_object(f"uploads/{aid}") == pdf

    retry = api_confirm(lenient_client, h, item_id, aid)
    assert retry.status_code == 200, retry.text
    assert storage.get_object(f"attachments/{item_id}/{aid}/original") == pdf


@pytest.mark.parametrize("deleted_by", ["self", "superuser"])
def test_user_deletion_succeeds_and_logs_when_storage_is_down(
    client: TestClient,
    superuser_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
    caplog: pytest.LogCaptureFixture,
    deleted_by: str,
) -> None:
    h = authentication_token_from_email(client=client, email=random_email(), db=db)
    user_id = client.get(f"{settings.API_V1_STR}/users/me", headers=h).json()["id"]
    item_id = api_create_item(client, h)
    upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf")

    app.dependency_overrides[get_storage] = lambda: _FailingStorage(storage)
    try:
        with caplog.at_level(logging.ERROR):
            if deleted_by == "self":
                r = client.delete(f"{settings.API_V1_STR}/users/me", headers=h)
            else:
                r = client.delete(
                    f"{settings.API_V1_STR}/users/{user_id}",
                    headers=superuser_token_headers,
                )
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert r.status_code == 200
    assert r.json() == {"message": "User deleted successfully"}
    db.expire_all()
    assert db.get(User, uuid.UUID(user_id)) is None
    assert attachment_rows(db, item_id) == []
    assert any(item_id in rec.getMessage() for rec in caplog.records)
