import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.config import settings
from app.core.storage import Storage
from app.models import Attachment
from tests.utils.attachments import (
    api_confirm,
    api_create_item,
    api_list,
    api_presign,
    presign_and_upload,
    upload_and_confirm,
)
from tests.utils.files import (
    make_executable,
    make_jpeg,
    make_pdf,
)
from tests.utils.item import create_random_item


def test_list_returns_confirmed_pdf_and_download_gives_same_bytes(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    pdf = make_pdf()
    aid = upload_and_confirm(
        client, normal_user_token_headers, item_id, pdf, "application/pdf", "my doc.pdf"
    )

    r = api_list(client, normal_user_token_headers, item_id)
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    entry = body["data"][0]
    assert set(entry) == {
        "id",
        "filename",
        "content_type",
        "size",
        "created_at",
        "download_url",
        "thumbnail_url",
    }
    assert entry["id"] == aid
    assert entry["filename"] == "my doc.pdf"
    assert entry["content_type"] == "application/pdf"
    assert entry["size"] == len(pdf)
    assert entry["thumbnail_url"] is None

    dl = httpx.get(entry["download_url"])
    assert dl.status_code == 200
    assert dl.content == pdf
    assert dl.headers["content-disposition"] == 'attachment; filename="my doc.pdf"'


def test_list_only_ready_ordered_desc_by_created_at(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    h = normal_user_token_headers
    a = upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf", "a.pdf")
    b = upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf", "b.pdf")
    c = upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf", "c.pdf")
    api_presign(client, h, item_id)  # pending
    rej = presign_and_upload(client, h, item_id, make_executable(), "image/png")
    assert api_confirm(client, h, item_id, rej).status_code == 422

    base = datetime.now(UTC)
    for offset, aid in enumerate([b, c, a]):  # b oldest, then c, a newest
        row = db.get(Attachment, uuid.UUID(aid))
        assert row is not None
        row.created_at = base + timedelta(minutes=offset)
        db.add(row)
    db.commit()

    body = api_list(client, h, item_id).json()
    assert body["count"] == 3
    assert [e["id"] for e in body["data"]] == [a, c, b]


def test_list_has_thumbnail_url_for_image_and_null_for_pdf(
    client: TestClient, normal_user_token_headers: dict[str, str], storage: Storage
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    h = normal_user_token_headers
    img = upload_and_confirm(
        client, h, item_id, make_jpeg(300, 200), "image/jpeg", "p.jpg"
    )
    pdf = upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf")

    entries = {e["id"]: e for e in api_list(client, h, item_id).json()["data"]}
    assert entries[pdf]["thumbnail_url"] is None
    thumb = httpx.get(entries[img]["thumbnail_url"])
    assert thumb.status_code == 200
    assert thumb.content == storage.get_object(
        f"attachments/{item_id}/{img}/thumb.webp"
    )


def test_list_urls_use_public_host_and_600s_expiry(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    h = normal_user_token_headers
    upload_and_confirm(client, h, item_id, make_jpeg(100, 100), "image/jpeg", "p.jpg")
    entry = api_list(client, h, item_id).json()["data"][0]
    public = urlsplit(settings.S3_PUBLIC_ENDPOINT_URL or settings.S3_ENDPOINT_URL)
    for url in (entry["download_url"], entry["thumbnail_url"]):
        parts = urlsplit(url)
        assert (parts.scheme, parts.netloc) == (public.scheme, public.netloc)
        assert parse_qs(parts.query)["X-Amz-Expires"] == ["600"]


def test_download_content_disposition_is_safe_for_odd_filenames(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    h = normal_user_token_headers
    upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf", 'a"b;c.pdf')
    upload_and_confirm(
        client, h, item_id, make_pdf(), "application/pdf", "rapoarte șț.pdf"
    )
    for entry in api_list(client, h, item_id).json()["data"]:
        dl = httpx.get(entry["download_url"])
        assert dl.status_code == 200
        cd = dl.headers["content-disposition"]
        assert cd.startswith("attachment; filename=")
        assert "\n" not in cd and "\r" not in cd
        if entry["filename"].startswith("rapoarte"):
            assert "filename*=UTF-8''rapoarte%20%C8%99%C8%9B.pdf" in cd
        else:
            assert 'filename="a_b_c.pdf"' in cd


def test_list_item_not_found_foreign_and_superuser(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    superuser_token_headers: dict[str, str],
    db: Session,
) -> None:
    assert (
        api_list(client, normal_user_token_headers, str(uuid.uuid4())).status_code
        == 404
    )
    foreign = create_random_item(db)
    assert (
        api_list(client, normal_user_token_headers, str(foreign.id)).status_code == 403
    )
    r = api_list(client, superuser_token_headers, str(foreign.id))
    assert r.status_code == 200
    assert r.json() == {"data": [], "count": 0}


def test_longest_unicode_filename_round_trips_to_the_download_header(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    name = "📄ș" * 200 + ".pdf"  # 404 chars, 4- and 2-byte UTF-8
    kept = name[:255]

    upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf", name)
    entry = api_list(client, h, item_id).json()["data"][0]
    dl = httpx.get(entry["download_url"])

    assert entry["filename"] == kept
    assert dl.status_code == 200, dl.text
    cd = dl.headers["content-disposition"]
    assert unquote(cd.split("filename*=UTF-8''", 1)[1]) == kept
