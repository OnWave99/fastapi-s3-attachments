"""Attachment operations. Uses the database, storage and processing."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlmodel import Session, and_, col, func, or_, select
from sqlmodel import delete as sql_delete

from app.attachments.processing import (
    ALLOWED_CONTENT_TYPES,
    AttachmentRejected,
    process_upload,
    sanitize_filename,
)
from app.core.config import settings
from app.core.storage import Storage
from app.models import Attachment, AttachmentListItem, Item

__all__ = [
    "AttachmentRejected",
    "Expired",
    "InProgress",
    "LimitReached",
    "NotFound",
    "confirm",
    "create_upload",
    "delete",
    "delete_item_files",
    "list_ready",
]

UPLOAD_URL_TTL_SECONDS = 5 * 60
DOWNLOAD_URL_TTL_SECONDS = 10 * 60
logger = logging.getLogger(__name__)

PENDING_TTL = timedelta(hours=1)
# Longer than the worst case of the storage calls in one confirm: 3 calls with
# their timeouts and retries take about 7 minutes. An older claim is abandoned.
PROCESSING_TIMEOUT = timedelta(minutes=15)


class NotFound(Exception):
    pass


class LimitReached(Exception):
    pass


class Expired(Exception):
    pass


class InProgress(Exception):
    pass


def upload_key(attachment_id: uuid.UUID) -> str:
    return f"uploads/{attachment_id}"


def original_key(item_id: uuid.UUID, attachment_id: uuid.UUID) -> str:
    return f"attachments/{item_id}/{attachment_id}/original"


def thumb_key(item_id: uuid.UUID, attachment_id: uuid.UUID) -> str:
    return f"attachments/{item_id}/{attachment_id}/thumb.webp"


def _discard_upload(storage: Storage, attachment_id: uuid.UUID) -> None:
    """Best effort. The database change is committed, and `uploads/` expires after 1 day."""
    try:
        storage.delete_object(upload_key(attachment_id))
    except Exception:
        logger.exception("Failed to delete upload for attachment %s", attachment_id)


def _delete_attachment_files(
    storage: Storage, item_id: uuid.UUID, attachment_id: uuid.UUID
) -> None:
    """Best effort. Log errors, do not raise them."""
    try:
        storage.delete_prefix(f"attachments/{item_id}/{attachment_id}/")
        storage.delete_object(upload_key(attachment_id))
    except Exception:
        logger.exception(
            "Failed to delete files of attachment %s of item %s", attachment_id, item_id
        )


def _delete_expired_pending(session: Session, storage: Storage, item: Item) -> None:
    item_id = item.id
    now = datetime.now(UTC)
    expired = session.exec(
        select(Attachment)
        .where(
            Attachment.item_id == item_id,
            col(Attachment.created_at) < now - PENDING_TTL,
            or_(
                Attachment.status == "pending",
                and_(
                    Attachment.status == "processing",
                    col(Attachment.processing_started_at) < now - PROCESSING_TIMEOUT,
                ),
            ),
        )
        # Do not wait for a confirm that has the row locked for a moment.
        .with_for_update(skip_locked=True)
    ).all()
    expired_ids = [row.id for row in expired]
    for row in expired:
        session.delete(row)
    session.commit()
    for attachment_id in expired_ids:
        _delete_attachment_files(storage, item_id, attachment_id)


def create_upload(
    session: Session,
    storage: Storage,
    item: Item,
    filename: str,
    content_type: str,
) -> tuple[Attachment, dict[str, Any], datetime]:
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise AttachmentRejected("content type not allowed")
    _delete_expired_pending(session, storage, item)
    # Lock the item so that parallel presigns do not all pass the limit check.
    # The lock stays until the new row is committed.
    session.exec(select(Item.id).where(Item.id == item.id).with_for_update()).one()
    count = session.exec(
        select(func.count())
        .select_from(Attachment)
        .where(
            Attachment.item_id == item.id,
            col(Attachment.status).in_(["ready", "pending", "processing"]),
        )
    ).one()
    if count >= settings.ATTACHMENT_MAX_PER_ITEM:
        raise LimitReached
    attachment = Attachment(
        item_id=item.id,
        filename=sanitize_filename(filename),
        declared_content_type=content_type,
    )
    session.add(attachment)
    session.commit()
    session.refresh(attachment)
    presigned = storage.presign_post(
        key=upload_key(attachment.id),
        content_type=content_type,
        max_bytes=settings.ATTACHMENT_MAX_BYTES,
        expires_in=UPLOAD_URL_TTL_SECONDS,
    )
    expires_at = datetime.now(UTC) + timedelta(seconds=UPLOAD_URL_TTL_SECONDS)
    return attachment, presigned, expires_at


def _delete_old_rejected(session: Session, item_id: uuid.UUID) -> None:
    """Keep only the newest rejected rows of an item, so that a client cannot
    fill the table with failed uploads."""
    newest = (
        select(Attachment.id)
        .where(Attachment.item_id == item_id, Attachment.status == "rejected")
        .order_by(col(Attachment.created_at).desc())
        .limit(settings.ATTACHMENT_MAX_PER_ITEM)
    )
    session.exec(
        sql_delete(Attachment).where(
            col(Attachment.item_id) == item_id,
            col(Attachment.status) == "rejected",
            col(Attachment.id).not_in(newest),
        )
    )


def _lock_row(session: Session, attachment_id: uuid.UUID) -> Attachment | None:
    return session.exec(
        select(Attachment)
        .where(Attachment.id == attachment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()


def _reload_claim(
    session: Session,
    storage: Storage,
    item_id: uuid.UUID,
    attachment_id: uuid.UUID,
    claimed_at: datetime,
) -> Attachment:
    """Lock the claimed row again. Raise if this confirm does not own it now."""
    row = _lock_row(session, attachment_id)
    if row is None:
        # Deleted while this confirm worked: delete the files that it wrote.
        session.rollback()
        _delete_attachment_files(storage, item_id, attachment_id)
        raise NotFound
    if row.status != "processing" or row.processing_started_at != claimed_at:
        # Another confirm took over the claim after PROCESSING_TIMEOUT.
        session.rollback()
        raise InProgress
    return row


def _unclaim(session: Session, attachment_id: uuid.UUID, claimed_at: datetime) -> None:
    """Best effort. Set the row back to pending, so that a retry can work. If
    this fails too, the claim ends after PROCESSING_TIMEOUT."""
    try:
        session.rollback()
        row = _lock_row(session, attachment_id)
        if (
            row is not None
            and row.status == "processing"
            and row.processing_started_at == claimed_at
        ):
            row.status = "pending"
            row.processing_started_at = None
            session.add(row)
        session.commit()
    except Exception:
        logger.exception("Failed to release the claim on attachment %s", attachment_id)


def confirm(
    session: Session, storage: Storage, item: Item, attachment_id: uuid.UUID
) -> Attachment:
    item_id = item.id
    attachment = _lock_row(session, attachment_id)
    if attachment is None or attachment.item_id != item_id:
        raise NotFound
    if attachment.status == "ready":
        return attachment
    if attachment.status == "rejected":
        raise AttachmentRejected(attachment.rejection_reason or "file rejected")
    now = datetime.now(UTC)
    if (
        attachment.status == "processing"
        and attachment.processing_started_at is not None
        and attachment.processing_started_at > now - PROCESSING_TIMEOUT
    ):
        raise InProgress
    if attachment.created_at < now - PENDING_TTL:
        raise Expired
    declared_content_type = attachment.declared_content_type
    # Claim the row and end the transaction. No transaction, lock or database
    # connection stays open during the storage calls and the image processing.
    attachment.status = "processing"
    attachment.processing_started_at = now
    session.add(attachment)
    session.commit()
    try:
        return _process(
            session, storage, item_id, attachment_id, now, declared_content_type
        )
    except AttachmentRejected, InProgress, NotFound:
        raise
    except Exception:
        _unclaim(session, attachment_id, now)
        raise


def _process(
    session: Session,
    storage: Storage,
    item_id: uuid.UUID,
    attachment_id: uuid.UUID,
    claimed_at: datetime,
    declared_content_type: str,
) -> Attachment:
    data = storage.get_object(upload_key(attachment_id))
    if data is None:
        row = _reload_claim(session, storage, item_id, attachment_id, claimed_at)
        row.status = "pending"
        row.processing_started_at = None
        session.add(row)
        session.commit()
        raise AttachmentRejected("file not uploaded")
    try:
        processed = process_upload(data, declared_content_type)
    except AttachmentRejected as e:
        row = _reload_claim(session, storage, item_id, attachment_id, claimed_at)
        row.status = "rejected"
        row.rejection_reason = e.reason
        row.processing_started_at = None
        session.add(row)
        _delete_old_rejected(session, item_id)
        session.commit()
        _discard_upload(storage, attachment_id)
        raise
    storage.put_object(
        original_key(item_id, attachment_id), processed.original, processed.content_type
    )
    if processed.thumbnail is not None:
        storage.put_object(
            thumb_key(item_id, attachment_id), processed.thumbnail, "image/webp"
        )
    row = _reload_claim(session, storage, item_id, attachment_id, claimed_at)
    row.status = "ready"
    row.has_thumbnail = processed.thumbnail is not None
    row.content_type = processed.content_type
    row.size = len(processed.original)
    row.processing_started_at = None
    session.add(row)
    # Copy the row for the response. After the commit, another request can
    # delete the row, so it must not be loaded again.
    result = Attachment.model_validate(row.model_dump())
    # Commit before the cleanup. If the upload is deleted and the commit then
    # fails, a retry gives the wrong error "file not uploaded".
    session.commit()
    _discard_upload(storage, attachment_id)
    return result


def list_ready(
    session: Session, storage: Storage, item: Item
) -> list[AttachmentListItem]:
    rows = session.exec(
        select(Attachment)
        .where(Attachment.item_id == item.id, Attachment.status == "ready")
        .order_by(col(Attachment.created_at).desc())
    ).all()
    return [
        AttachmentListItem(
            id=row.id,
            filename=row.filename,
            content_type=row.content_type,
            size=row.size,
            created_at=row.created_at,
            download_url=storage.presign_get(
                original_key(item.id, row.id), row.filename, DOWNLOAD_URL_TTL_SECONDS
            ),
            thumbnail_url=storage.presign_get(
                thumb_key(item.id, row.id), "thumbnail.webp", DOWNLOAD_URL_TTL_SECONDS
            )
            if row.has_thumbnail
            else None,
        )
        for row in rows
    ]


def delete(
    session: Session, storage: Storage, item: Item, attachment_id: uuid.UUID
) -> None:
    attachment = session.get(Attachment, attachment_id)
    if attachment is None or attachment.item_id != item.id:
        raise NotFound
    session.delete(attachment)
    session.commit()
    # Database first. The storage delete is best effort: files left behind do no harm.
    _delete_attachment_files(storage, item.id, attachment_id)


def delete_item_files(storage: Storage, item_ids: list[uuid.UUID]) -> None:
    """Best effort. Delete all stored files of the items. Log errors, do not raise them."""
    for item_id in item_ids:
        try:
            storage.delete_prefix(f"attachments/{item_id}/")
        except Exception:
            logger.exception("Failed to delete files of item %s", item_id)
