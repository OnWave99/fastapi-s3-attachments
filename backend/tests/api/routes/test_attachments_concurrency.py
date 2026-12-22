import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.pool import QueuePool
from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import engine
from app.core.storage import Storage, get_storage
from app.main import app
from app.models import Attachment, Item
from tests.utils.attachments import (
    Clock,
    api_confirm,
    api_create_item,
    api_delete,
    api_list,
    api_presign,
    attachment_rows,
    presign_and_upload,
    stored_keys,
    upload_and_confirm,
)
from tests.utils.files import (
    make_jpeg,
    make_pdf,
)


def _lock_waiters() -> int:
    """Count the connections that wait for a row lock on `attachment`."""
    with engine.connect() as conn:
        waiting: int = conn.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                "AND query ILIKE '%attachment%'"
            )
        ).scalar_one()
    return waiting


def _connections_in_use() -> int:
    assert isinstance(engine.pool, QueuePool)
    return engine.pool.checkedout()


def _wait_until(condition: Callable[[], bool], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


class _BlockingStorage:
    """Real storage, but the operation in `block` waits until the test sets
    `release`. The test can then look at a confirm in the middle of its work."""

    def __init__(self, real: Storage, block: str = "get_object") -> None:
        self._real = real
        self._block = block
        self.entered = threading.Event()
        self.release = threading.Event()
        self.get_calls = 0
        self.put_keys: list[str] = []
        self._count = threading.Lock()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def _hold(self, operation: str) -> None:
        if operation == self._block:
            self.entered.set()
            self.release.wait(timeout=30)

    def get_object(self, key: str) -> bytes | None:
        with self._count:
            self.get_calls += 1
        self._hold("get_object")
        return self._real.get_object(key)

    def put_object(self, key: str, data: bytes, content_type: str) -> None:
        with self._count:
            self.put_keys.append(key)
        self._hold("put_object")
        self._real.put_object(key, data, content_type)


@pytest.mark.parametrize("operation", ["get_object", "put_object"])
def test_confirm_holds_no_database_connection_during_storage_calls(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    storage: Storage,
    operation: str,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    aid = presign_and_upload(
        lenient_client, h, item_id, make_jpeg(300, 200), "image/jpeg", "p.jpg"
    )
    blocking = _BlockingStorage(storage, block=operation)
    app.dependency_overrides[get_storage] = lambda: blocking
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                before = _connections_in_use()
                confirm = pool.submit(api_confirm, lenient_client, h, item_id, aid)
                assert blocking.entered.wait(timeout=10)
                held = _connections_in_use() - before
            finally:
                blocking.release.set()
            confirmed = confirm.result(timeout=30)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert held == 0
    assert confirmed.status_code == 200, confirmed.text


def test_concurrent_confirms_make_one_ready_object(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    item_id = api_create_item(client, normal_user_token_headers)
    pdf = make_pdf()
    aid = presign_and_upload(
        client, normal_user_token_headers, item_id, pdf, "application/pdf"
    )

    def run() -> int:
        return int(
            api_confirm(client, normal_user_token_headers, item_id, aid).status_code
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: run(), range(2)))
    # The second confirm gets 409 if it comes while the first one works.
    assert sorted(codes) in ([200, 200], [200, 409])

    db.expire_all()
    row = db.get(Attachment, uuid.UUID(aid))
    assert row is not None and row.status == "ready"
    assert storage.get_object(f"attachments/{item_id}/{aid}/original") == pdf
    assert storage.get_object(f"uploads/{aid}") is None


def test_concurrent_presigns_never_exceed_the_limit(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(client, h)
    for _ in range(settings.ATTACHMENT_MAX_PER_ITEM - 1):
        db.add(
            Attachment(
                item_id=uuid.UUID(item_id),
                filename="f.pdf",
                declared_content_type="application/pdf",
                status="ready",
            )
        )
    db.commit()

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(
            pool.map(lambda _: api_presign(client, h, item_id).status_code, range(8))
        )

    assert sorted(codes) == [200] + [409] * 7
    db.expire_all()
    total = db.exec(
        select(Attachment).where(Attachment.item_id == uuid.UUID(item_id))
    ).all()
    assert len(total) == settings.ATTACHMENT_MAX_PER_ITEM


def test_parallel_confirms_download_and_store_the_file_exactly_once(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    aid = presign_and_upload(
        lenient_client, h, item_id, make_jpeg(300, 200), "image/jpeg", "p.jpg"
    )
    n = 6
    blocking = _BlockingStorage(storage)
    app.dependency_overrides[get_storage] = lambda: blocking
    try:
        with ThreadPoolExecutor(max_workers=n) as pool:
            try:
                futures = [
                    pool.submit(api_confirm, lenient_client, h, item_id, aid)
                    for _ in range(n)
                ]
                assert blocking.entered.wait(timeout=10)
                # One confirm downloads the file. The others must stop with 409
                # and must not download the file too.
                assert _wait_until(lambda: sum(f.done() for f in futures) >= n - 1)
            finally:
                blocking.release.set()
            responses = [f.result(timeout=30) for f in futures]
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert sorted(r.status_code for r in responses) == [200] + [409] * (n - 1)
    assert blocking.get_calls == 1
    assert blocking.put_keys == [
        f"attachments/{item_id}/{aid}/original",
        f"attachments/{item_id}/{aid}/thumb.webp",
    ]
    assert [a.status for a in attachment_rows(db, item_id)] == ["ready"]


def test_concurrent_presigns_clearing_stale_rows_fill_exactly_to_the_limit(
    lenient_client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    limit = settings.ATTACHMENT_MAX_PER_ITEM
    stale = [
        Attachment(
            item_id=uuid.UUID(item_id),
            filename="old.pdf",
            declared_content_type="application/pdf",
            created_at=datetime.now(UTC) - timedelta(hours=2),
        )
        for _ in range(limit)
    ]
    db.add_all(stale)
    db.commit()
    stale_ids = {a.id for a in stale}
    n = limit + 5

    with ThreadPoolExecutor(max_workers=n) as pool:
        codes = list(
            pool.map(
                lambda _: api_presign(lenient_client, h, item_id).status_code, range(n)
            )
        )

    assert sorted(codes) == [200] * limit + [409] * 5
    rows = attachment_rows(db, item_id)
    assert len(rows) == limit
    assert not stale_ids & {a.id for a in rows}
    assert {a.status for a in rows} == {"pending"}


def test_concurrent_deletes_of_one_attachment_all_succeed_or_404(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    aid = upload_and_confirm(lenient_client, h, item_id, make_pdf(), "application/pdf")
    n = 5
    held: list[int] = []
    guard = threading.Lock()

    def hold_first_delete(*args: Any) -> None:
        # after_cursor_execute: the first DELETE of the row keeps its row lock
        # until every other request has read the row and queued behind it.
        statement: str = args[2]
        if not statement.startswith("DELETE FROM attachment"):
            return
        with guard:
            if held:
                return
            held.append(threading.get_ident())
        _wait_until(lambda: _lock_waiters() >= n - 1)

    event.listen(engine, "after_cursor_execute", hold_first_delete)
    try:
        with ThreadPoolExecutor(max_workers=n) as pool:
            codes = list(
                pool.map(
                    lambda _: api_delete(lenient_client, h, item_id, aid).status_code,
                    range(n),
                )
            )
    finally:
        event.remove(engine, "after_cursor_execute", hold_first_delete)

    assert held  # The requests overlapped as the test expects.
    assert 200 in codes
    assert set(codes) <= {200, 404}
    assert attachment_rows(db, item_id) == []
    assert stored_keys(storage, f"attachments/{item_id}/") == []


def test_stale_cleanup_never_deletes_an_attachment_confirmed_meanwhile(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
    service_clock: type[Clock],
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    aid = presign_and_upload(lenient_client, h, item_id, make_pdf(), "application/pdf")
    # The confirm starts 55 minutes after the upload, inside the 1-hour window.
    service_clock.current = datetime.now(UTC) + timedelta(minutes=55)
    blocking = _BlockingStorage(storage)
    app.dependency_overrides[get_storage] = lambda: blocking
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                confirm = pool.submit(api_confirm, lenient_client, h, item_id, aid)
                # The confirm is past the expiry check.
                assert blocking.entered.wait(timeout=10)
                # The hour ends while the confirm still processes the file.
                service_clock.current += timedelta(minutes=6)
                presign = pool.submit(api_presign, lenient_client, h, item_id)
                _wait_until(lambda: presign.done() or _lock_waiters() > 0)
            finally:
                blocking.release.set()
            confirmed = confirm.result(timeout=30)
            presigned = presign.result(timeout=30)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    statuses = {str(a.id): a.status for a in attachment_rows(db, item_id)}
    assert statuses.get(aid) == "ready"
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "ready"
    assert presigned.status_code == 200
    stored = {k.split("/")[2] for k in stored_keys(storage, f"attachments/{item_id}/")}
    assert stored <= set(statuses)  # No file is left without its row.
    listed = api_list(lenient_client, h, item_id).json()["data"]
    assert [e["id"] for e in listed] == [aid]


def test_deleting_the_item_while_a_confirm_runs_leaves_no_files_behind(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    aid = presign_and_upload(
        lenient_client, h, item_id, make_jpeg(300, 200), "image/jpeg", "p.jpg"
    )
    blocking = _BlockingStorage(storage)
    app.dependency_overrides[get_storage] = lambda: blocking
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                confirm = pool.submit(api_confirm, lenient_client, h, item_id, aid)
                assert blocking.entered.wait(timeout=10)
                delete = pool.submit(
                    lenient_client.delete,
                    f"{settings.API_V1_STR}/items/{item_id}",
                    headers=h,
                )
                _wait_until(lambda: delete.done() or _lock_waiters() > 0)
            finally:
                blocking.release.set()
            # The confirm response depends on timing. The end state must not.
            confirm.result(timeout=30)
            deleted = delete.result(timeout=30)
    finally:
        app.dependency_overrides.pop(get_storage, None)

    assert deleted.status_code == 200
    db.expire_all()
    assert db.get(Item, uuid.UUID(item_id)) is None
    assert db.get(Attachment, uuid.UUID(aid)) is None
    assert stored_keys(storage, f"attachments/{item_id}/") == []


def test_confirm_does_not_500_when_its_attachment_is_deleted_right_after_commit(
    lenient_client: TestClient,
    normal_user_token_headers: dict[str, str],
    db: Session,
    storage: Storage,
) -> None:
    h = normal_user_token_headers
    item_id = api_create_item(lenient_client, h)
    aid = presign_and_upload(lenient_client, h, item_id, make_pdf(), "application/pdf")
    delete_finished = threading.Event()

    def hold_confirm_after_its_commit(session: OrmSession) -> None:
        # Runs inside the commit of the confirm, before the response is built.
        if any(
            isinstance(o, Attachment)
            and o.__dict__.get("id") == uuid.UUID(aid)
            and o.__dict__.get("status") == "ready"
            for o in session.identity_map.values()
        ):
            delete_finished.wait(timeout=10)

    blocking = _BlockingStorage(storage)
    app.dependency_overrides[get_storage] = lambda: blocking
    event.listen(OrmSession, "after_commit", hold_confirm_after_its_commit)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                confirm = pool.submit(api_confirm, lenient_client, h, item_id, aid)
                assert blocking.entered.wait(timeout=10)
                delete = pool.submit(api_delete, lenient_client, h, item_id, aid)
                delete.add_done_callback(lambda _: delete_finished.set())
                _wait_until(lambda: delete.done() or _lock_waiters() > 0)
            finally:
                blocking.release.set()
            deleted = delete.result(timeout=30)
            confirmed = confirm.result(timeout=30)
    finally:
        event.remove(OrmSession, "after_commit", hold_confirm_after_its_commit)
        app.dependency_overrides.pop(get_storage, None)

    assert deleted.status_code == 200
    assert attachment_rows(db, item_id) == []
    assert stored_keys(storage, f"attachments/{item_id}/") == []
    assert confirmed.status_code in (200, 404)
