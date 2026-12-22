import uuid
from typing import Any

from fastapi import APIRouter, HTTPException

from app.api.deps import CurrentUser, SessionDep, StorageDep
from app.attachments import service
from app.models import (
    AttachmentCreate,
    AttachmentPublic,
    AttachmentsPublic,
    AttachmentUploadPublic,
    Item,
    Message,
)

router = APIRouter(prefix="/items/{id}/attachments", tags=["attachments"])


def _get_item(session: SessionDep, current_user: CurrentUser, id: uuid.UUID) -> Item:
    item = session.get(Item, id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    if not current_user.is_superuser and (item.owner_id != current_user.id):
        raise HTTPException(status_code=403, detail="Not enough permissions")
    return item


@router.post("", response_model=AttachmentUploadPublic)
def create_attachment_upload(
    *,
    session: SessionDep,
    storage: StorageDep,
    current_user: CurrentUser,
    id: uuid.UUID,
    attachment_in: AttachmentCreate,
) -> Any:
    """
    Request a presigned POST to upload a file directly to storage.
    """
    item = _get_item(session, current_user, id)
    try:
        attachment, presigned, expires_at = service.create_upload(
            session, storage, item, attachment_in.filename, attachment_in.content_type
        )
    except service.AttachmentRejected as e:
        raise HTTPException(status_code=422, detail=e.reason)
    except service.LimitReached:
        raise HTTPException(status_code=409, detail="Attachment limit reached")
    return AttachmentUploadPublic(
        attachment_id=attachment.id,
        upload_url=presigned["url"],
        fields=presigned["fields"],
        expires_at=expires_at,
    )


@router.post("/{attachment_id}/confirm", response_model=AttachmentPublic)
def confirm_attachment(
    *,
    session: SessionDep,
    storage: StorageDep,
    current_user: CurrentUser,
    id: uuid.UUID,
    attachment_id: uuid.UUID,
) -> Any:
    """
    Validate an uploaded file and make the attachment ready.
    """
    item = _get_item(session, current_user, id)
    try:
        return service.confirm(session, storage, item, attachment_id)
    except service.NotFound:
        raise HTTPException(status_code=404, detail="Attachment not found")
    except service.AttachmentRejected as e:
        raise HTTPException(status_code=422, detail=e.reason)
    except service.Expired:
        raise HTTPException(status_code=410, detail="Upload expired")
    except service.InProgress:
        raise HTTPException(
            status_code=409, detail="Attachment confirmation in progress"
        )


@router.get("", response_model=AttachmentsPublic)
def list_attachments(
    session: SessionDep,
    storage: StorageDep,
    current_user: CurrentUser,
    id: uuid.UUID,
) -> Any:
    """
    List ready attachments with short-lived signed download URLs.
    """
    item = _get_item(session, current_user, id)
    data = service.list_ready(session, storage, item)
    return AttachmentsPublic(data=data, count=len(data))


@router.delete("/{attachment_id}")
def delete_attachment(
    *,
    session: SessionDep,
    storage: StorageDep,
    current_user: CurrentUser,
    id: uuid.UUID,
    attachment_id: uuid.UUID,
) -> Message:
    """
    Delete an attachment and its stored files.
    """
    item = _get_item(session, current_user, id)
    try:
        service.delete(session, storage, item, attachment_id)
    except service.NotFound:
        raise HTTPException(status_code=404, detail="Attachment not found")
    return Message(message="Attachment deleted successfully")
