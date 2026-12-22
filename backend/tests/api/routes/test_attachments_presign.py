import base64
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import settings
from app.core.storage import Storage
from app.models import Attachment
from tests.utils.attachments import (
    api_confirm,
    api_create_item,
    api_presign,
    attachment_rows,
    presign_and_upload,
    upload_to_storage,
)
from tests.utils.files import (
    make_pdf,
)
from tests.utils.item import create_random_item


def test_presign_item_not_found(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    r = api_presign(client, normal_user_token_headers, str(uuid.uuid4()))
    assert r.status_code == 404


def test_presign_foreign_item_forbidden_for_normal_user(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item = create_random_item(db)
    r = api_presign(client, normal_user_token_headers, str(item.id))
    assert r.status_code == 403


def test_21st_presign_on_same_item_is_409(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    for _ in range(settings.ATTACHMENT_MAX_PER_ITEM):
        assert (
            api_presign(client, normal_user_token_headers, item_id).status_code == 200
        )
    r = api_presign(client, normal_user_token_headers, item_id)
    assert r.status_code == 409


def test_stale_pending_rows_are_deleted_and_not_counted(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    stale_ids = [
        api_presign(client, normal_user_token_headers, item_id).json()["attachment_id"]
        for _ in range(settings.ATTACHMENT_MAX_PER_ITEM)
    ]
    assert api_presign(client, normal_user_token_headers, item_id).status_code == 409

    old = datetime.now(UTC) - timedelta(hours=1, minutes=1)
    for aid in stale_ids:
        row = db.get(Attachment, uuid.UUID(aid))
        assert row is not None
        row.created_at = old
        db.add(row)
    db.commit()

    r = api_presign(client, normal_user_token_headers, item_id)
    assert r.status_code == 200
    db.expire_all()
    remaining = db.exec(
        select(Attachment).where(Attachment.item_id == uuid.UUID(item_id))
    ).all()
    assert [str(a.id) for a in remaining] == [r.json()["attachment_id"]]


def test_presign_deletes_old_rows_whose_confirm_was_abandoned(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = api_presign(client, normal_user_token_headers, item_id).json()[
        "attachment_id"
    ]
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None
    row.created_at = datetime.now(UTC) - timedelta(hours=2)
    row.status = "processing"
    row.processing_started_at = row.created_at
    db.add(row)
    db.commit()

    r = api_presign(client, normal_user_token_headers, item_id)

    assert r.status_code == 200
    remaining = [str(a.id) for a in attachment_rows(db, item_id)]
    assert remaining == [r.json()["attachment_id"]]


def test_attachments_in_processing_count_toward_the_limit(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    for _ in range(settings.ATTACHMENT_MAX_PER_ITEM):
        aid = api_presign(client, normal_user_token_headers, item_id).json()[
            "attachment_id"
        ]
        row = db.get(Attachment, uuid.UUID(aid))
        assert row is not None
        row.status = "processing"
        row.processing_started_at = datetime.now(UTC)
        db.add(row)
    db.commit()

    assert api_presign(client, normal_user_token_headers, item_id).status_code == 409


def test_ready_attachments_count_toward_the_limit(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    for _ in range(settings.ATTACHMENT_MAX_PER_ITEM):
        db.add(
            Attachment(
                item_id=uuid.UUID(item_id),
                filename="a.pdf",
                declared_content_type="application/pdf",
                content_type="application/pdf",
                size=1,
                status="ready",
                created_at=datetime.now(UTC) - timedelta(days=3),
            )
        )
    db.commit()
    assert api_presign(client, normal_user_token_headers, item_id).status_code == 409


def test_rejected_attachments_do_not_count_toward_the_limit(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    for _ in range(settings.ATTACHMENT_MAX_PER_ITEM):
        db.add(
            Attachment(
                item_id=uuid.UUID(item_id),
                filename="a.pdf",
                declared_content_type="application/pdf",
                status="rejected",
            )
        )
    db.commit()
    r = api_presign(client, normal_user_token_headers, item_id)
    assert r.status_code == 200


def test_content_type_outside_allowlist_is_422_and_creates_no_row(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    r = api_presign(
        client,
        normal_user_token_headers,
        item_id,
        content_type="application/x-msdownload",
        filename="evil.exe",
    )
    assert r.status_code == 422
    db.expire_all()
    rows = db.exec(
        select(Attachment).where(Attachment.item_id == uuid.UUID(item_id))
    ).all()
    assert rows == []


def test_s3_key_never_contains_the_filename(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    r = api_presign(
        client, normal_user_token_headers, item_id, filename="../../etc/passwd"
    )
    assert r.status_code == 200
    body = r.json()
    assert body["fields"]["key"] == f"uploads/{body['attachment_id']}"


def test_presign_stores_sanitized_filename(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    r = api_presign(client, normal_user_token_headers, item_id, filename="C:\\x\\y.png")
    assert r.status_code == 200
    row = db.get(Attachment, uuid.UUID(r.json()["attachment_id"]))
    assert row is not None
    db.refresh(row)
    assert row.filename == "y.png"


def test_minio_rejects_oversized_upload(
    client: TestClient, normal_user_token_headers: dict[str, str], storage: Storage
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    presigned = api_presign(client, normal_user_token_headers, item_id).json()
    too_big = b"%PDF" + b"0" * settings.ATTACHMENT_MAX_BYTES  # MAX_BYTES + 4.
    up = upload_to_storage(
        presigned, too_big[: settings.ATTACHMENT_MAX_BYTES + 1], "application/pdf"
    )
    assert 400 <= up.status_code < 500, up.status_code
    assert storage.get_object(f"uploads/{presigned['attachment_id']}") is None


def test_minio_rejects_other_content_type_than_signed(
    client: TestClient, normal_user_token_headers: dict[str, str], storage: Storage
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    presigned = api_presign(client, normal_user_token_headers, item_id).json()
    fields = {**presigned["fields"], "Content-Type": "image/png"}
    up = httpx.post(
        presigned["upload_url"],
        data=fields,
        files={"file": ("ignored", make_pdf(), "image/png")},
    )
    assert 400 <= up.status_code < 500, up.status_code
    assert storage.get_object(f"uploads/{presigned['attachment_id']}") is None


def test_upload_of_exactly_max_bytes_is_accepted_and_confirmed(
    client: TestClient, normal_user_token_headers: dict[str, str], storage: Storage
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    header = b"%PDF-1.4\n"
    data = header + b"0" * (settings.ATTACHMENT_MAX_BYTES - len(header))

    aid = presign_and_upload(client, h, item_id, data, "application/pdf")
    r = api_confirm(client, h, item_id, aid)

    assert r.status_code == 200, r.text
    assert r.json()["size"] == settings.ATTACHMENT_MAX_BYTES
    assert storage.get_object(f"attachments/{item_id}/{aid}/original") == data


def test_upload_policy_expires_after_5_minutes_as_announced(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)

    before = datetime.now(UTC)
    body = api_presign(client, normal_user_token_headers, item_id).json()
    after = datetime.now(UTC)

    policy = json.loads(base64.b64decode(body["fields"]["policy"]))
    expiration = datetime.fromisoformat(policy["expiration"])  # second precision
    second = timedelta(seconds=1)
    assert before + timedelta(minutes=5) - second <= expiration
    assert expiration <= after + timedelta(minutes=5)
    announced = datetime.fromisoformat(body["expires_at"])
    assert abs(announced - expiration) <= second


def test_filename_that_is_not_valid_unicode_is_rejected_or_cleaned_never_500(
    lenient_client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(lenient_client, normal_user_token_headers)

    r = lenient_client.post(
        f"{settings.API_V1_STR}/items/{item_id}/attachments",
        headers={**normal_user_token_headers, "Content-Type": "application/json"},
        content=b'{"filename": "\\ud800.pdf", "content_type": "application/pdf"}',
    )

    assert r.status_code in (200, 422), r.status_code
    rows = attachment_rows(db, item_id)
    if r.status_code == 422:
        assert rows == []
    else:
        [row] = rows
        row.filename.encode("utf-8")  # storable and servable as UTF-8
