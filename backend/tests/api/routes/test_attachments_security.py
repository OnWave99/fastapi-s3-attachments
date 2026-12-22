import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.config import settings
from app.core.storage import Storage
from tests.utils.attachments import (
    api_create_item,
    api_list,
    api_presign,
    attachment_rows,
    upload_and_confirm,
)
from tests.utils.files import (
    make_jpeg,
    make_pdf,
)
from tests.utils.user import authentication_token_from_email
from tests.utils.utils import random_email


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", ""),
        ("GET", ""),
        ("POST", "/{aid}/confirm"),
        ("DELETE", "/{aid}"),
    ],
)
def test_attachment_routes_require_a_token_and_change_nothing_without_one(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    method: str,
    path: str,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = api_presign(client, normal_user_token_headers, item_id).json()[
        "attachment_id"
    ]

    r = client.request(
        method,
        f"{settings.API_V1_STR}/items/{item_id}/attachments{path.format(aid=aid)}",
        json={"filename": "a.pdf", "content_type": "application/pdf"},
    )

    assert r.status_code == 401
    assert r.json() == {"detail": "Not authenticated"}
    assert [(str(a.id), a.status) for a in attachment_rows(db, item_id)] == [
        (aid, "pending")
    ]


def test_presigned_post_cannot_be_pointed_at_another_users_file(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    victim = authentication_token_from_email(client=client, email=random_email(), db=db)
    victim_item = api_create_item(client, victim)
    pdf = make_pdf()
    victim_aid = upload_and_confirm(client, victim, victim_item, pdf, "application/pdf")
    victim_pending = api_presign(client, victim, victim_item).json()["attachment_id"]
    attacker_item = api_create_item(client, normal_user_token_headers)
    presigned = api_presign(client, normal_user_token_headers, attacker_item).json()

    targets = [
        f"attachments/{victim_item}/{victim_aid}/original",
        f"uploads/{victim_pending}",
    ]
    for key in targets:
        up = httpx.post(
            presigned["upload_url"],
            data={**presigned["fields"], "key": key},
            files={"file": ("x.pdf", b"%PDF-1.4 forged", "application/pdf")},
        )
        assert up.status_code == 403, (key, up.status_code)

    assert storage.get_object(targets[0]) == pdf
    assert storage.get_object(targets[1]) is None


def test_stored_files_are_only_readable_through_signed_urls(
    client: TestClient, normal_user_token_headers: dict[str, str], storage: Storage
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    aid = upload_and_confirm(
        client, h, item_id, make_jpeg(300, 200), "image/jpeg", "p.jpg"
    )
    entry = api_list(client, h, item_id).json()["data"][0]
    public = (settings.S3_PUBLIC_ENDPOINT_URL or settings.S3_ENDPOINT_URL).rstrip("/")
    base = f"{public}/{storage.bucket}/attachments/{item_id}/{aid}"

    assert httpx.get(f"{base}/original").status_code == 403
    assert httpx.get(f"{base}/thumb.webp").status_code == 403
    assert httpx.get(f"{public}/{storage.bucket}?list-type=2").status_code == 403
    # a signed URL cannot be re-pointed at another key
    retargeted = entry["download_url"].replace("/original?", "/thumb.webp?")
    assert retargeted != entry["download_url"]
    assert httpx.get(retargeted).status_code == 403
