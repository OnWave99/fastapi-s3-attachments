from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.attachments import service
from app.core.storage import Storage
from app.main import app
from tests.utils.attachments import Clock


@pytest.fixture(scope="module")
def lenient_client(storage: Storage) -> Generator[TestClient]:  # noqa: ARG001
    """The same as `client`, but a server error gives a 500 response. Requests
    `storage`, so that the app uses the test bucket."""
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def service_clock(monkeypatch: pytest.MonkeyPatch) -> type[Clock]:
    monkeypatch.setattr(Clock, "current", datetime.now(UTC))
    monkeypatch.setattr(service, "datetime", Clock)
    return Clock
