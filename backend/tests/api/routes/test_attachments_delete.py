import uuid

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.config import settings
from app.core.storage import Storage
from app.models import Attachment
from tests.utils.attachments import (
    api_create_item,
    api_delete,
    api_list,
    attachment_rows,
    stored_keys,
    upload_and_confirm,
)
from tests.utils.files import (
    make_pdf,
)
from tests.utils.item import create_random_item
from tests.utils.user import authentication_token_from_email
from tests.utils.utils import random_email


def test_delete_attachment_removes_row_and_prefix(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = upload_and_confirm(
        client, normal_user_token_headers, item_id, make_pdf(), "application/pdf"
    )
    assert stored_keys(storage, f"attachments/{item_id}/{aid}/")

    r = api_delete(client, normal_user_token_headers, item_id, aid)

    assert r.status_code == 200
    assert "message" in r.json()
    db.expire_all()
    assert db.get(Attachment, uuid.UUID(aid)) is None
    assert stored_keys(storage, f"attachments/{item_id}/{aid}/") == []


def test_delete_attachment_not_found_foreign_and_other_item(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    other_id = api_create_item(client, h)
    aid = upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf")

    assert api_delete(client, h, str(uuid.uuid4()), aid).status_code == 404
    assert api_delete(client, h, item_id, str(uuid.uuid4())).status_code == 404
    foreign = create_random_item(db)
    assert api_delete(client, h, str(foreign.id), aid).status_code == 403
    assert api_delete(client, h, other_id, aid).status_code == 404
    assert stored_keys(storage, f"attachments/{item_id}/{aid}/")


def test_delete_item_cascades_rows_and_files(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    aid = upload_and_confirm(client, h, item_id, make_pdf(), "application/pdf")
    assert stored_keys(storage, f"attachments/{item_id}/")

    r = client.delete(f"{settings.API_V1_STR}/items/{item_id}", headers=h)

    assert r.status_code == 200
    db.expire_all()
    assert db.get(Attachment, uuid.UUID(aid)) is None
    assert stored_keys(storage, f"attachments/{item_id}/") == []


def test_delete_user_me_cleans_all_item_prefixes(
    client: TestClient, db: Session, storage: Storage
) -> None:

    email = random_email()
    h = authentication_token_from_email(client=client, email=email, db=db)
    ids = [api_create_item(client, h), api_create_item(client, h)]
    for i in ids:
        upload_and_confirm(client, h, i, make_pdf(), "application/pdf")
        assert stored_keys(storage, f"attachments/{i}/")

    r = client.delete(f"{settings.API_V1_STR}/users/me", headers=h)

    assert r.status_code == 200
    for i in ids:
        assert stored_keys(storage, f"attachments/{i}/") == []


def test_delete_user_as_superuser_cleans_all_item_prefixes(
    client: TestClient,
    superuser_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:

    h = authentication_token_from_email(client=client, email=random_email(), db=db)
    user_id = client.get(f"{settings.API_V1_STR}/users/me", headers=h).json()["id"]
    ids = [api_create_item(client, h), api_create_item(client, h)]
    for i in ids:
        upload_and_confirm(client, h, i, make_pdf(), "application/pdf")

    r = client.delete(
        f"{settings.API_V1_STR}/users/{user_id}", headers=superuser_token_headers
    )

    assert r.status_code == 200
    for i in ids:
        assert stored_keys(storage, f"attachments/{i}/") == []


def test_superuser_can_delete_an_attachment_on_any_item(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    superuser_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    aid = upload_and_confirm(
        client, normal_user_token_headers, item_id, make_pdf(), "application/pdf"
    )

    r = api_delete(client, superuser_token_headers, item_id, aid)

    assert r.status_code == 200
    assert r.json() == {"message": "Attachment deleted successfully"}
    assert attachment_rows(db, item_id) == []
    assert stored_keys(storage, f"attachments/{item_id}/{aid}/") == []


def test_foreign_user_cannot_delete_an_item_or_its_files(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    owner = authentication_token_from_email(client=client, email=random_email(), db=db)
    item_id = api_create_item(client, owner)
    aid = upload_and_confirm(client, owner, item_id, make_pdf(), "application/pdf")

    r = client.delete(
        f"{settings.API_V1_STR}/items/{item_id}", headers=normal_user_token_headers
    )

    assert r.status_code == 403
    assert stored_keys(storage, f"attachments/{item_id}/") == [
        f"attachments/{item_id}/{aid}/original"
    ]
    assert api_list(client, owner, item_id).json()["count"] == 1
