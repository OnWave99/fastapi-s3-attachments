# 001 - Tracer: upload and confirm one PDF, end to end

**Status:** done
**Parent PRD:** `prds/001-item-attachments.md`
**Blocked by:** None
**User stories:** 1, 2 (main path), 3 (main path)

## What to build

The first full path through all layers. An owner requests a presigned POST URL, uploads a PDF directly to MinIO and confirms it. The attachment becomes `ready`, and the file is at the final key.

This slice adds:
- The infrastructure: the `minio` service in `compose.yml`, its variables in `.env`, and the S3_* and ATTACHMENT_* settings (PRD, *Config*).
- All of `app/core/storage.py` (all functions in the PRD). This includes `ensure_bucket` with the lifecycle rule on `uploads/`, called from `scripts/prestart.sh`.
- `StorageDep`.
- The `attachment` table, the Alembic migration and the `Item.attachments` relationship.
- `app/attachments/processing.py`: only `process_upload`, which accepts a PDF detected with `filetype`.
- `app/attachments/service.py`: `create_upload` and the main path of `confirm`.
- `app/api/routes/attachments.py` with the two POST routes.

See PRD, *Implementation decisions*, for signatures, S3 keys and TTLs.

Test fixture: one bucket for each pytest session, emptied and deleted at the end. `conftest.py` also cleans the `attachment` table. The test environment sets `S3_PUBLIC_ENDPOINT_URL=http://minio:9000`.

## First path

`POST /items/{id}/attachments` (PDF) creates a `pending` row. A real `httpx` upload goes to `upload_url`. `POST .../confirm` sets `status=ready`. The object is at `attachments/{item_id}/{aid}/original`, and `uploads/{aid}` is deleted.

## Acceptance criteria

- [x] `docker compose up` starts a healthy `minio`. `backend` depends on it.
- [x] `prestart.sh` creates the bucket and the lifecycle rule. A second run gives no error.
- [x] Storage test: after `put_object`, `get_object` returns the same bytes. After `delete_prefix`, `get_object` returns `None`.
- [x] If `FASTAPI_ENV != development` and `S3_SECRET_KEY == "changethis"`, the app does not start.
- [x] Presign on an own item gives 200 with `{attachment_id, upload_url, fields, expires_at}` and a `pending` row.
- [x] An `httpx` upload of a PDF of 10 MB or less to `upload_url` succeeds.
- [x] Confirm gives 200, `status=ready`, `content_type=application/pdf` and the correct `size`. `original` exists, and `uploads/{aid}` does not.
- [x] Presign and confirm: item does not exist gives 404. Item of another user (not a superuser) gives 403. A superuser can use all items. An `aid` from a different item gives 404.
- [x] The Alembic migration runs up and down with no errors.
- [x] The existing tests still pass.
