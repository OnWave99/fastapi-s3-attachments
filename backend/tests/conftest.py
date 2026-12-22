import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, delete

from app.core.config import settings
from app.core.db import engine, init_db
from app.core.storage import Storage, get_storage
from app.main import app
from app.models import Attachment, Item, User
from tests.utils.user import authentication_token_from_email
from tests.utils.utils import get_superuser_token_headers


@pytest.fixture(scope="session", autouse=True)
def db() -> Generator[Session]:
    with Session(engine) as session:
        init_db(session)
        yield session
        session.execute(delete(Attachment))
        statement = delete(Item)
        session.execute(statement)
        statement = delete(User)
        session.execute(statement)
        session.commit()


@pytest.fixture(scope="session")
def storage() -> Generator[Storage]:
    """Real MinIO, with a unique bucket per pytest session, emptied and removed at the end."""
    original_bucket = settings.S3_BUCKET
    settings.S3_BUCKET = f"test-{uuid.uuid4().hex[:12]}"
    get_storage.cache_clear()
    storage = get_storage()
    storage.ensure_bucket()
    yield storage
    storage.delete_bucket()
    get_storage.cache_clear()
    settings.S3_BUCKET = original_bucket


@pytest.fixture(scope="module")
def client(storage: Storage) -> Generator[TestClient]:  # noqa: ARG001
    """Requests `storage`, so that the app uses the test bucket."""
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def superuser_token_headers(client: TestClient) -> dict[str, str]:
    return get_superuser_token_headers(client)


@pytest.fixture(scope="module")
def normal_user_token_headers(client: TestClient, db: Session) -> dict[str, str]:
    return authentication_token_from_email(
        client=client, email=settings.EMAIL_TEST_USER, db=db
    )
