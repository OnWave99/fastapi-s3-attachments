import io
import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session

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
    make_executable,
    make_jpeg,
    make_jpeg_with_exif,
    make_pdf,
    make_pixel_bomb,
    make_truncated_jpeg,
)
from tests.utils.item import create_random_item


def test_pdf_upload_and_confirm_end_to_end(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    pdf = make_pdf()

    r = api_presign(client, normal_user_token_headers, item_id)
    assert r.status_code == 200
    presigned = r.json()
    assert set(presigned) == {"attachment_id", "upload_url", "fields", "expires_at"}
    aid = presigned["attachment_id"]

    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None and row.status == "pending"

    up = upload_to_storage(presigned, pdf, "application/pdf")
    assert up.status_code in (200, 201, 204), up.text
    assert storage.get_object(f"uploads/{aid}") == pdf

    r = api_confirm(client, normal_user_token_headers, item_id, aid)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["content_type"] == "application/pdf"
    assert body["size"] == len(pdf)

    assert storage.get_object(f"attachments/{item_id}/{aid}/original") == pdf
    assert storage.get_object(f"uploads/{aid}") is None


def test_superuser_can_presign_and_confirm_on_any_item(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    item = create_random_item(db)
    r = api_presign(client, superuser_token_headers, str(item.id))
    assert r.status_code == 200
    presigned = r.json()
    assert upload_to_storage(presigned, make_pdf(), "application/pdf").status_code in (
        200,
        201,
        204,
    )
    r = api_confirm(
        client, superuser_token_headers, str(item.id), presigned["attachment_id"]
    )
    assert r.status_code == 200


def test_confirm_foreign_item_forbidden_for_normal_user(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item = create_random_item(db)
    r = api_confirm(client, normal_user_token_headers, str(item.id), str(uuid.uuid4()))
    assert r.status_code == 403


def test_confirm_attachment_of_another_item_is_404(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_a = api_create_item(client, normal_user_token_headers)
    item_b = api_create_item(client, normal_user_token_headers)
    aid = api_presign(client, normal_user_token_headers, item_a).json()["attachment_id"]
    r = api_confirm(client, normal_user_token_headers, item_b, aid)
    assert r.status_code == 404


def test_confirm_unknown_item_and_attachment_are_404(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    r = api_confirm(
        client, normal_user_token_headers, str(uuid.uuid4()), str(uuid.uuid4())
    )
    assert r.status_code == 404
    item_id = api_create_item(client, normal_user_token_headers)
    r = api_confirm(client, normal_user_token_headers, item_id, str(uuid.uuid4()))
    assert r.status_code == 404


def test_confirm_executable_declared_as_png_is_rejected_and_upload_deleted(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, make_executable(), "image/png"
    )

    r = api_confirm(client, normal_user_token_headers, item_id, aid)
    assert r.status_code == 422
    assert r.json()["detail"]

    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None
    assert row.status == "rejected"
    assert row.rejection_reason == r.json()["detail"]
    assert storage.get_object(f"uploads/{aid}") is None


def test_confirm_jpeg_declared_as_png_is_rejected(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, make_jpeg(), "image/png"
    )

    r = api_confirm(client, normal_user_token_headers, item_id, aid)
    assert r.status_code == 422
    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None and row.status == "rejected"
    assert storage.get_object(f"uploads/{aid}") is None


def test_confirm_without_uploaded_object_is_422_and_stays_pending(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = api_presign(client, normal_user_token_headers, item_id).json()[
        "attachment_id"
    ]

    r = api_confirm(client, normal_user_token_headers, item_id, aid)
    assert r.status_code == 422
    assert r.json()["detail"] == "file not uploaded"
    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None
    assert row.status == "pending" and row.rejection_reason is None


def test_second_confirm_on_ready_returns_same_200(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, make_pdf(), "application/pdf"
    )
    first = api_confirm(client, normal_user_token_headers, item_id, aid)
    second = api_confirm(client, normal_user_token_headers, item_id, aid)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()


def test_second_confirm_on_rejected_returns_same_422(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, make_executable(), "image/png"
    )
    first = api_confirm(client, normal_user_token_headers, item_id, aid)
    second = api_confirm(client, normal_user_token_headers, item_id, aid)
    assert first.status_code == second.status_code == 422
    assert first.json() == second.json()


def test_an_item_keeps_only_the_newest_rejected_attachments(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    limit = settings.ATTACHMENT_MAX_PER_ITEM
    item_id = api_create_item(client, normal_user_token_headers)
    old = datetime.now(UTC) - timedelta(minutes=30)
    for i in range(limit):
        db.add(
            Attachment(
                item_id=uuid.UUID(item_id),
                filename=f"old{i}.png",
                declared_content_type="image/png",
                status="rejected",
                rejection_reason="file type not allowed",
                created_at=old + timedelta(seconds=i),
            )
        )
    db.commit()
    aid = presign_and_upload(
        client,
        normal_user_token_headers,
        item_id,
        make_executable(),
        "image/png",
        "new.png",
    )

    r = api_confirm(client, normal_user_token_headers, item_id, aid)

    assert r.status_code == 422
    rejected = {
        a.filename for a in attachment_rows(db, item_id) if a.status == "rejected"
    }
    assert len(rejected) == limit
    assert "new.png" in rejected
    assert "old0.png" not in rejected


def test_confirm_on_stale_pending_is_410(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, make_pdf(), "application/pdf"
    )
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None
    row.created_at = datetime.now(UTC) - timedelta(hours=1, minutes=1)
    db.add(row)
    db.commit()

    r = api_confirm(client, normal_user_token_headers, item_id, aid)
    assert r.status_code == 410


def _claim(db: Session, aid: str, minutes_ago: int) -> None:
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None
    row.status = "processing"
    row.processing_started_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    db.add(row)
    db.commit()


def test_confirm_while_another_confirm_works_is_409(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, make_pdf(), "application/pdf"
    )
    _claim(db, aid, minutes_ago=1)

    r = api_confirm(client, normal_user_token_headers, item_id, aid)

    assert r.status_code == 409
    assert r.json()["detail"] == "Attachment confirmation in progress"
    assert [a.status for a in attachment_rows(db, item_id)] == ["processing"]


def test_confirm_takes_over_a_claim_older_than_15_minutes(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, make_pdf(), "application/pdf"
    )
    _claim(db, aid, minutes_ago=16)

    r = api_confirm(client, normal_user_token_headers, item_id, aid)

    assert r.status_code == 200, r.text
    [row] = attachment_rows(db, item_id)
    assert (row.status, row.processing_started_at) == ("ready", None)


def test_confirm_jpeg_with_exif_stores_clean_original_and_thumbnail(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client,
        normal_user_token_headers,
        item_id,
        make_jpeg_with_exif(400, 200, orientation=6),
        "image/jpeg",
    )

    r = api_confirm(client, normal_user_token_headers, item_id, aid)
    assert r.status_code == 200, r.text

    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None
    assert row.status == "ready" and row.has_thumbnail is True
    base = f"attachments/{item_id}/{aid}"
    original = storage.get_object(f"{base}/original")
    thumb = storage.get_object(f"{base}/thumb.webp")
    assert original is not None and thumb is not None
    assert row.size == len(original)
    assert Image.open(io.BytesIO(original)).size == (200, 400)
    assert len(Image.open(io.BytesIO(original)).getexif()) == 0
    assert Image.open(io.BytesIO(thumb)).format == "WEBP"
    assert storage.get_object(f"uploads/{aid}") is None


def test_confirm_pdf_has_no_thumbnail(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, make_pdf(), "application/pdf"
    )

    assert (
        api_confirm(client, normal_user_token_headers, item_id, aid).status_code == 200
    )

    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None and row.has_thumbnail is False
    assert storage.get_object(f"attachments/{item_id}/{aid}/thumb.webp") is None


def test_confirm_pixel_bomb_and_truncated_image_are_422_rejected(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    for data, declared in [
        (make_pixel_bomb(), "image/png"),
        (make_truncated_jpeg(), "image/jpeg"),
    ]:
        aid = presign_and_upload(
            client, normal_user_token_headers, item_id, data, declared
        )
        r = api_confirm(client, normal_user_token_headers, item_id, aid)
        assert r.status_code == 422
        db.expire_all()
        row = db.get(Attachment, uuid.UUID(aid))
        assert row is not None and row.status == "rejected"


def test_empty_upload_is_refused_and_confirm_says_not_uploaded(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    presigned = api_presign(client, h, item_id).json()

    up = upload_to_storage(presigned, b"", "application/pdf")
    r = api_confirm(client, h, item_id, presigned["attachment_id"])

    assert 400 <= up.status_code < 500, up.status_code
    assert r.status_code == 422
    assert r.json()["detail"] == "file not uploaded"
    assert [a.status for a in attachment_rows(db, item_id)] == ["pending"]
