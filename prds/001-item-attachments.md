# PRD: Item attachments

## Overview
Items have only a `title` and a `description`. Users cannot attach files, such as photos or PDFs, to an item. This feature adds attachments to items. The files go to S3-compatible storage (MinIO). The client uploads each file directly to storage with a **presigned POST**. At confirmation, the backend checks the file content, removes EXIF data from images and makes a thumbnail. Backend only. New libraries: `boto3`, `Pillow`, `filetype`.

## User stories

### 1. S3 storage in development and in tests
As a developer, I want a MinIO service and one storage module, so that the backend can store files and only one module imports boto3.
- [ ] `compose.yml` has a `minio` service with a healthcheck. `backend` depends on it with `service_healthy`.
- [ ] `prestart.sh` creates the `S3_BUCKET` bucket if it does not exist. It adds a lifecycle rule that deletes objects under `uploads/` after 1 day. It keeps the lifecycle rules of other owners. A second run gives no error.
- [ ] A test does `put_object`, then `get_object`, then `delete_prefix` on a real MinIO. It gets the same bytes back, then nothing.
- [ ] Each pytest session uses its own bucket. At the end, the tests empty the bucket and delete it.
- [ ] If `FASTAPI_ENV != development` and `S3_SECRET_KEY == "changethis"`, the app does not start. This is the same check as for `SECRET_KEY`.
- [ ] Storage calls have a connect timeout of 5 s, a read timeout of 30 s and at most 3 retries.

### 2. Request an upload URL for an item
As an item owner, I want to request a presigned upload, so that I can upload a file directly to storage.
- [ ] `POST /api/v1/items/{id}/attachments` with `{filename, content_type}` returns `{attachment_id, upload_url, fields, expires_at}`. It creates an `Attachment` row with `status=pending`.
- [ ] A real upload with `httpx` (multipart with `fields` and `file`) to `upload_url` succeeds for a file of 10 MB or less.
- [ ] MinIO rejects an upload of `ATTACHMENT_MAX_BYTES + 1` bytes with a 4xx status. No object appears in the bucket.
- [ ] MinIO rejects an upload with a `Content-Type` that is different from the signed one.
- [ ] Item does not exist: 404. Item of another user (not a superuser): 403. A superuser can use all items.
- [ ] A `content_type` that is not on the allowlist gives 422, and no row is created.
- [ ] The backend reduces a `filename` to a safe base name. It removes paths (`../../etc/passwd`, `C:\x\y.png`), control characters (C0, DEL and C1) and invisible format characters (BiDi overrides, zero-width characters). It cuts the name to 255 characters. The names `.` and `..` become `file`. S3 keys contain only UUIDs.
- [ ] When the item already has 20 attachments that are `ready`, or `pending` or `processing` and not expired: 409.
- [ ] Parallel presign requests on one item cannot go past the limit. The item row is locked until the new row is committed.
- [ ] A new presign deletes the rows of the item that are older than 1 hour and are `pending`, or `processing` with a claim older than 15 minutes. These rows do not count toward the limit.

### 3. Confirm an upload (file that is not an image)
As an item owner, I want to confirm my upload, so that the backend checks the file and shows it.
- [ ] `POST /items/{id}/attachments/{aid}/confirm` after the upload of a valid PDF gives 200, `status=ready`, `content_type=application/pdf` and the correct `size`. The object is at `attachments/{item_id}/{aid}/original`. `uploads/{aid}` does not exist.
- [ ] Confirm with no uploaded object gives 422 with the reason "file not uploaded". The row stays `pending`.
- [ ] An executable uploaded as `image/png` gives 422 with a reason about the file type. The row gets `status=rejected`. The object in `uploads/` is deleted.
- [ ] An allowed type that is different from the declared type (PNG declared, JPEG uploaded) gives 422 and `rejected`.
- [ ] A second confirm on a `ready` row gives the same 200 response. A second confirm on a `rejected` row gives the same 422.
- [ ] Confirm on a `pending` row older than 1 hour gives 410.
- [ ] Only one confirm works on an attachment at a time. A confirm sets `status=processing` and commits before it calls storage. A second confirm during that time gives 409. A claim older than 15 minutes is abandoned, and the next confirm takes it over.
- [ ] No database transaction, row lock or connection stays open during the storage calls and the image processing of a confirm.
- [ ] If storage or the database fails during a confirm, the row goes back to `pending`, and a retry works.
- [ ] The backend commits the database change before it deletes `uploads/{aid}`. If the delete fails, the response does not change, and the error goes to the log.
- [ ] If the attachment is deleted while a confirm works, the confirm deletes the files that it wrote and gives 404. If it is deleted right after the commit, the confirm gives 200.
- [ ] An item keeps only its 20 newest `rejected` rows. A new rejection deletes the older ones.
- [ ] Permissions are the same as in story 2. An `aid` that is not on the item gives 404.

### 4. Images are cleaned and get a thumbnail
As an item owner, I want my photos stored with no location data and with a preview, so that I share less personal data and lists load fast.
- [ ] A JPEG with EXIF (GPS and orientation 6) is stored with no EXIF, XMP or comments, and with the correct rotated dimensions.
- [ ] Re-encoded JPEG, PNG and WebP files keep their ICC color profile.
- [ ] JPEG, PNG and WebP images get a `thumb.webp`. Its longest side is 256 px or less, and it keeps the aspect ratio.
- [ ] An animated GIF is stored byte for byte, so the animation stays. The thumbnail comes from the first frame.
- [ ] A camera JPEG with a second embedded image (MPO) is a still image. Only the first image is kept.
- [ ] All other animated images (for example, animated WebP) give 422 and `rejected`, because they would keep EXIF.
- [ ] An image that is small on disk but larger than 40 MP (decompression bomb) gives 422 "image too large" and `rejected`. Pixels are not decoded.
- [ ] Only the decoder of the detected type opens the file. A file with JPEG magic bytes that is in a different layout (for example, PhotoCD) gives 422.
- [ ] A damaged image (valid header, truncated data) gives 422 and `rejected`.
- [ ] The processing logic has unit tests with no S3 and no database: bytes in, bytes or an error out.

### 5. List and download attachments
As an item owner, I want to list attachments with download links, so that I can see or download the files.
- [ ] `GET /items/{id}/attachments` returns `{data: [...], count}` with only `ready` attachments, newest `created_at` first.
- [ ] Each element has `id, filename, content_type, size, created_at, download_url, thumbnail_url`. `thumbnail_url` is `null` for a PDF.
- [ ] A download of `download_url` with `httpx` returns the bytes of the original and the header `Content-Disposition: attachment; filename="<name>"`.
- [ ] The URLs are signed with `S3_PUBLIC_ENDPOINT_URL` and expire after 10 minutes.
- [ ] Permissions are the same as in story 2.

### 6. Delete attachments, and delete files with items and users
As an item owner, I want deleted data removed from storage too, so that no files stay behind.
- [ ] `DELETE /items/{id}/attachments/{aid}` gives 200 `Message`. The row is deleted, and the prefix `attachments/{item_id}/{aid}/` is empty.
- [ ] `DELETE /items/{id}` deletes the attachment rows (CASCADE) and all of the prefix `attachments/{item_id}/`.
- [ ] `DELETE /users/{id}` and `DELETE /users/me` delete the prefixes of all items of the user. The item IDs are collected before the commit.
- [ ] If S3 gives an error after the commit, the response is still a success, and the error goes to the log. A test uses a storage that fails.
- [ ] If S3 reports per-key errors in a batch delete, `delete_prefix` raises `StorageError`.
- [ ] Permissions are the same as in story 2.

## Implementation decisions

**`app/core/storage.py` (new, deep module):** the only module that imports boto3. It has two clients. The internal client (`S3_ENDPOINT_URL`) does the operations. The public client (`S3_PUBLIC_ENDPOINT_URL`, or the internal URL if not set) only signs URLs, because the signature includes the host. SigV4, path-style addressing.
- `presign_post(key, content_type, max_bytes, expires_in)` → `{url, fields}`. The policy has `content-length-range [1, max_bytes]` and the exact `Content-Type`.
- `presign_get(key, filename, expires_in)` → `str`, with `ResponseContentDisposition=attachment; filename="..."`. The name is reduced to safe ASCII. If that changes the name, `filename*=UTF-8''...` (RFC 5987) is added.
- `get_object(key)` → `bytes | None`. `None` if the object does not exist. The response body is always closed.
- `put_object(key, data, content_type)` → `None`.
- `delete_object(key)` and `delete_prefix(prefix)` → `None`. `delete_prefix` pages through `list_objects_v2` and deletes in batches of 1000 or fewer. It raises `StorageError` if S3 reports per-key errors.
- `ensure_bucket()` → `None`. Can run more than once. It creates the bucket and merges the `uploads/` lifecycle rule with the rules that exist.
- Available as a FastAPI dependency (`StorageDep`), so that tests can replace it to make S3 fail.

**`app/attachments/processing.py` (new, deep module, pure):** has no access to S3 or the database.
- `sanitize_filename(name)` → `str`. See story 2 for the rules. `"` and `;` become `_`. If the result is empty, the name is `"file"`.
- `process_upload(data, declared_content_type)` → `ProcessedFile(content_type, original: bytes, thumbnail: bytes | None)`, or it raises `AttachmentRejected(reason)`.
- Allowlist: `image/jpeg`, `image/png`, `image/webp`, `image/gif`, `application/pdf`. `filetype` detects the type from magic bytes. If the detected type is different from the declared type, the file is rejected.
- Images: Pillow opens the file only with the decoder of the detected type. The pixel count is checked from the header before decoding (limit 40 MP; `Image.MAX_IMAGE_PIXELS` is also set). Then `ImageOps.exif_transpose`, and re-encoding in the same format with no metadata except transparency and the ICC profile. An animated GIF is kept as it is. A camera MPO JPEG is a still image. Other animated images are rejected. The thumbnail is WebP, made with `thumbnail((256, 256))`.

**`app/attachments/service.py` (new, deep module):** controls the database, storage and processing. It raises domain exceptions (`NotFound`, `LimitReached`, `Expired`, `AttachmentRejected`). The routes map them to HTTP statuses. `InProgress` gives 409.
- `create_upload(session, storage, item, filename, content_type)` → `(Attachment, presigned)`. It deletes the `pending` rows of the item that are older than 1 hour (`SKIP LOCKED`), locks the item row, checks the limit and creates the row.
- `confirm(session, storage, item, attachment_id)` → `Attachment`. Repeated calls on `ready` or `rejected` give the same result. It locks the row for a short time, sets `status=processing` and `processing_started_at`, and commits. Then it downloads, processes and writes the files with no transaction. At the end, it locks the row again and checks that it still owns the claim (else `NotFound` or `InProgress`). On success, it writes the original (and the thumbnail) to the final key, sets `status=ready`, commits, then deletes `uploads/{aid}` (best effort). On a rejection, it sets `status=rejected`, saves the reason, deletes the older rejected rows of the item past the newest 20, commits, deletes `uploads/{aid}` (best effort) and raises `AttachmentRejected`. On any other error, it sets the row back to `pending` (best effort) and raises the error.
- `list_ready(session, storage, item)` → `AttachmentsPublic` with `AttachmentListItem` elements (no `status`) and presigned URLs.
- `delete(session, storage, item, attachment_id)` → `None`. Database commit first, then storage (best effort).
- `delete_item_files(storage, item_ids)` → `None`. Best effort. Errors go to the log.

**S3 keys:** `uploads/{attachment_id}` (temporary), `attachments/{item_id}/{attachment_id}/original`, `attachments/{item_id}/{attachment_id}/thumb.webp`. A key never contains the file name.

**`app/api/routes/attachments.py` (new, thin wiring):** the 4 routes under `/items/{id}/attachments`. They use the owner or superuser check (404/403) and map the exceptions: `LimitReached` to 409, `Expired` to 410, `AttachmentRejected` to 422, `NotFound` to 404.

**`app/api/routes/items.py` and `users.py` (modified, thin wiring):** after the `commit` of a delete, they call `service.delete_item_files`. In `delete_user`, the item IDs are collected before the bulk delete on `Item`.

**`app/main.py` (modified):** the 422 handler writes the response body as ASCII-escaped JSON. A lone surrogate in a request (valid JSON) then gives 422, not 500.

**Data model:** new table `attachment`:
- `id: UUID` primary key, `item_id: UUID` foreign key to `item.id` with `ondelete=CASCADE`, indexed
- `filename: str` (max 255), `declared_content_type: str` (max 100), `content_type: str | None`, `size: int | None`, `has_thumbnail: bool = False`
- `status: str` (`pending` | `processing` | `ready` | `rejected`), `rejection_reason: str | None` (max 255)
- `processing_started_at: datetime | None`, UTC: when a confirm claimed the row. Set only while the status is `processing`.
- `created_at: datetime`, UTC
- Relationship `Item.attachments` with `cascade_delete=True`. Public models: `AttachmentPublic` (the confirm response, with `status`), `AttachmentListItem`, `AttachmentsPublic`, `AttachmentCreate`, `AttachmentUploadPublic`.

**Existing data:** no data migration. The Alembic migrations only create the table and add `processing_started_at`. Existing items have no attachments.

**Config (`Settings`):** `S3_ENDPOINT_URL`, `S3_PUBLIC_ENDPOINT_URL | None`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` (checked for `changethis`), `S3_BUCKET="app-attachments"`, `S3_REGION="us-east-1"`, `ATTACHMENT_MAX_BYTES=10485760`, `ATTACHMENT_MAX_PER_ITEM=20`. Added to `.env` and to `compose.yml` (backend and minio). Tests that run in the backend container set `S3_PUBLIC_ENDPOINT_URL=http://minio:9000`.

**Infra and delivery:**
- Docker Compose deploy: MinIO (`chainguard/minio`, pinned to a digest) also runs in `compose.deploy.yml`. Traefik serves the S3 API at `s3.${DOMAIN}`, and `S3_PUBLIC_ENDPOINT_URL=https://s3.${DOMAIN}`.
- FastAPI Cloud deploy: needs an external S3-compatible bucket. `deploy.yml` gives the S3 settings to `prestart.sh`, which creates the bucket. `deployment.md` lists the variables and secrets.
- CI: `test-backend.yml` starts `minio` with `db`.

**System limits:**
- Transactions: a confirm holds a row lock only in two short transactions. Storage calls and Pillow run with no transaction and no database connection. The worst case of the storage calls in one confirm is about 7 minutes (3 calls, each with a 5 s connect timeout, a 30 s read timeout and 4 attempts). The claim timeout of 15 minutes is longer than that.
- Client boundary: browsers upload directly to the bucket with a presigned POST. An external bucket needs a CORS rule (see `deployment.md`). The MinIO service accepts all origins. Downloads and thumbnails open as links or images, which need no CORS rule.
- Growth: for each item, at most 20 rows are `ready`, `pending` or `processing`, and at most 20 rows are `rejected`. The next presign deletes expired and abandoned rows. The lifecycle rule deletes `uploads/` objects after 1 day. The number of items for each user has no limit (as in the template), and there are no storage quotas or rate limits (out of scope).
- Config parity: the S3 settings are in `Settings`, `.env`, `compose.yml`, `compose.deploy.yml`, the CI and deploy workflows and the deployment docs.
- Dependency failures: storage down during a confirm gives 5xx, and the row goes back to `pending`. A failed database commit keeps the upload for a retry. Storage down during a delete still gives success, and the error goes to the log.

**TTLs:** presigned upload 5 min. A `pending` row expires after 1 hour. Presigned download 10 min. Lifecycle rule on `uploads/`: 1 day.

**Tests:** real MinIO, uploads and downloads with `httpx`. `tests/utils/files.py` makes the test files in code: JPEG with GPS and orientation, PNG, animated GIF, minimal PDF, disguised executable, pixel bomb, truncated image, MPO JPEG, PhotoCD with JPEG magic bytes. `conftest.py` also cleans the `attachment` table.

## Out of scope
- React frontend and regeneration of the TypeScript client
- Preview or thumbnail for PDF (`pypdfium2`)
- A job that finds S3 objects left behind after an S3 failure (known limit)
- Virus scan
- Storage quotas per user
- Rename of attachments
- Asynchronous processing (Celery or a queue)
- Rate limits for presign and confirm (a concern for the whole app)
- Animated GIFs keep their own comments and XMP, because they are stored byte for byte (known limit)
