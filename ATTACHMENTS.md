# Item Attachments

This project is based on `fastapi/full-stack-fastapi-template` and adds full-stack direct-to-S3 file attachments to items (FastAPI backend + React upload UI + Playwright E2E tests).

`README.md` gives the high-level overview. This document covers the detailed API reference, local test commands, and known limits.

## What It Does

- Attach files to an item, list ready attachments with signed download links, and delete them.
- **Allowed types:** JPEG, PNG, WebP, GIF, and PDF.
- **Default limits:** 10 MB per file (`ATTACHMENT_MAX_BYTES`) and 20 attachments per item (`ATTACHMENT_MAX_PER_ITEM`).
- Inspects file contents (magic bytes) to verify the real type matches the declared `content_type`.
- Strips metadata (EXIF/GPS, XMP, comments) from still images while preserving ICC color profiles and EXIF orientation.
- Generates a WebP thumbnail (max 256 px, preserving aspect ratio) for images.
- Deletes stored files when an attachment, item, or user is deleted.

## How an Upload Works

1. The client requests a presigned POST upload URL from the backend (`POST /api/v1/items/{id}/attachments`).
2. The client uploads the file directly to S3-compatible storage (MinIO) using the returned URL and form fields.
3. The client calls the confirm endpoint (`POST /api/v1/items/{id}/attachments/{attachment_id}/confirm`).
4. The backend claims the row in a short transaction, releases the database connection, downloads and validates the file, cleans images and builds thumbnails, uploads the final objects, and marks the attachment `ready`.
5. Ready attachments appear in the list endpoint with short-lived signed download and thumbnail URLs.

**TTLs:** presigned upload URLs expire after **5 minutes**, pending uploads expire after **1 hour**, signed download URLs expire after **10 minutes**, and an S3 lifecycle rule deletes abandoned `uploads/` objects after **1 day**.

## API

All routes are under `/api/v1/items/{id}/attachments` and require the item owner or a superuser.

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/` | Create a pending attachment and return a presigned POST (`upload_url`, `fields`, `expires_at`) |
| `POST` | `/{attachment_id}/confirm` | Validate the uploaded file, process images, and mark the attachment `ready` |
| `GET` | `/` | List `ready` attachments (newest first) with signed `download_url` and `thumbnail_url` |
| `DELETE` | `/{attachment_id}` | Delete an attachment row and its stored files |

**Error codes:**

| Status | Meaning |
| --- | --- |
| `403` | The item belongs to another user |
| `404` | The item or attachment does not exist |
| `409` | The item reached its attachment limit, or a confirmation is already in progress |
| `410` | The pending upload expired (older than 1 hour) |
| `422` | The file is missing, damaged, mismatched, or not an allowed type |

## Run Locally

Requires Docker, `uv`, and `bun` (for building the frontend static bundle mounted by `app/main.py`).

1. Start PostgreSQL and MinIO from the project root:

   ```bash
   docker compose up -d --wait db minio
   ```

2. Build the frontend assets mounted by the backend (or create an empty `backend/app/frontend` directory for API-only development):

   ```bash
   bun ci && bun run --filter frontend build
   ```

3. Install backend dependencies, run migrations, and initialize the S3 bucket:

   ```bash
   cd backend
   uv sync
   uv run bash scripts/prestart.sh
   ```

4. Start the development server:

   ```bash
   uv run fastapi dev
   ```

5. Open `http://localhost:8000/docs` to try the API.

> The committed `.env` contains development-only defaults (`changethis`). Replace all passwords and keys before deploying.

## Run the Tests

> **Warning:** The test suite clears all users, items, and attachments in the database it connects to. Use a dedicated test database.

1. Create a test database from the project root:

   ```bash
   docker compose exec db createdb -U postgres app_test
   ```

2. Run migrations and execute `pytest` (uses real PostgreSQL and a temporary per-session bucket on real MinIO):

   ```bash
   cd backend
   export DATABASE_URL=postgresql://postgres:changethis@localhost:5432/app_test
   uv run alembic upgrade head
   FASTAPI_ENV=development uv run pytest
   ```

3. Restore your environment when finished:

   ```bash
   unset DATABASE_URL
   ```

To run the test suite inside Docker Compose instead, see [backend/README.md](backend/README.md).

## Main Files

| Path | Responsibility |
| --- | --- |
| [backend/app/api/routes/attachments.py](backend/app/api/routes/attachments.py) | Attachment HTTP endpoints and status mapping |
| [backend/app/attachments/service.py](backend/app/attachments/service.py) | Upload lifecycle, concurrency/claiming, and cleanup |
| [backend/app/attachments/processing.py](backend/app/attachments/processing.py) | Pure file validation, filename sanitization, and image processing |
| [backend/app/core/storage.py](backend/app/core/storage.py) | S3/MinIO storage wrapper (only module importing `boto3`) |
| [frontend/src/components/Items/ItemAttachments.tsx](frontend/src/components/Items/ItemAttachments.tsx) | React drag-and-drop upload dialog, progress bar, and thumbnail list |
| [frontend/tests/attachments.spec.ts](frontend/tests/attachments.spec.ts) | Playwright browser E2E test against real MinIO |
| [prds/001-item-attachments.md](prds/001-item-attachments.md) | Requirements, implementation decisions, and system limits |
| [issues/](issues/) | Vertical-slice breakdown used to build the feature |

New backend dependencies: `boto3` (S3 storage), `Pillow` (image processing), and `filetype` (magic-byte detection).

## Known Limits

- If S3 fails during a delete after the database commit, files can remain in the bucket (the error is logged).
- Animated GIFs are stored byte-for-byte to preserve animation, so they keep their metadata.
- PDFs are checked by magic bytes, have no thumbnail, and keep their metadata.
- Virus scanning, per-user storage quotas, and rate limiting are out of scope.

## Deployment

See [deployment.md](deployment.md) (FastAPI Cloud with an external S3-compatible provider) and [deployment-docker-compose.md](deployment-docker-compose.md) (self-hosted Docker Compose with MinIO and Traefik). External S3 providers must support **S3 Presigned POST** uploads and configure a CORS rule for the frontend origin.

## License

MIT, matching the upstream template. See [LICENSE](LICENSE).
