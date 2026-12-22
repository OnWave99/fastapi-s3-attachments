# FastAPI S3 Attachments

[![Test Backend](../../actions/workflows/test-backend.yml/badge.svg)](../../actions/workflows/test-backend.yml)
[![Test Docker Compose](../../actions/workflows/test-docker-compose.yml/badge.svg)](../../actions/workflows/test-docker-compose.yml)
[![Playwright Tests](../../actions/workflows/playwright.yml/badge.svg)](../../actions/workflows/playwright.yml)

A production-ready full-stack FastAPI + React application with **direct-to-S3 file attachments** — built on top of [`fastapi/full-stack-fastapi-template`](https://github.com/fastapi/full-stack-fastapi-template) with MinIO, PostgreSQL, Pillow, and Playwright end-to-end testing.

Browsers upload files directly to S3-compatible storage using **presigned POST policies** (keeping large binary payloads off the API server), while the backend validates real file types, strips image metadata, generates WebP thumbnails, and manages concurrency safely without holding database connections open during storage I/O.

## Upload & Processing Flow

```mermaid
sequenceDiagram
    participant Browser as React UI
    participant API as FastAPI Backend
    participant DB as PostgreSQL
    participant S3 as MinIO / S3

    Browser->>API: POST /api/v1/items/{id}/attachments
    API->>DB: Lock item, check limit (20), insert pending row
    API-->>Browser: { attachment_id, upload_url, fields, expires_at }

    Browser->>S3: Multipart POST (direct upload, size & Content-Type policy)
    S3-->>Browser: 204 No Content

    Browser->>API: POST /api/v1/items/{id}/attachments/{aid}/confirm
    API->>DB: Short tx: claim row (pending -> processing) & release connection
    API->>S3: Download uploads/{aid}
    API->>API: Magic-byte check, strip EXIF/XMP, build 256px WebP thumbnail
    API->>S3: Upload original + thumb.webp
    API->>DB: Short tx: mark ready & commit
    API->>S3: Delete temporary uploads/{aid} (best effort)
    API-->>Browser: 200 OK (AttachmentPublic)
```

## Key Features

### Direct-to-S3 Storage & Security
- **Presigned POST policies:** Enforces `content-length-range` (1 B to 10 MB) and exact `Content-Type` directly at S3/MinIO, with separate internal (`S3_ENDPOINT_URL`) and public signing (`S3_PUBLIC_ENDPOINT_URL`) clients for SigV4.
- **Content verification & hardening:** Validates magic bytes (`filetype`), restricts Pillow strictly to the detected format decoder (preventing decoder-confusion files such as PhotoCD with JPEG headers), and rejects decompression bombs (> 40 MP) before decoding pixels.
- **Privacy & image processing:** Strips EXIF/GPS, XMP, and comments from still images while applying EXIF orientation and preserving ICC color profiles; handles camera MPO JPEGs as still photos; preserves animated GIFs byte-for-byte; generates WebP thumbnails (≤ 256 px).
- **Safe filenames & headers:** Sanitizes client filenames against path traversal, C0/C1/DEL control characters, and invisible Unicode BiDi/zero-width marks (`Cf`), serves downloads with RFC 5987 `Content-Disposition: attachment`, and stores all S3 objects under UUID-only keys.

### Concurrency & Reliability
- **Non-blocking confirmation state machine:** `confirm` transitions `pending → processing` in a short transaction and releases the PostgreSQL connection back to the pool before S3 I/O and Pillow CPU work (verified directly via `QueuePool.checkedout() == 0`).
- **Safe retries & race handling:** Parallel confirms fail fast (`409`), abandoned claims time out after 15 minutes, storage/DB failures roll back to `pending` for retry, concurrent deletes clean up files written mid-flight, and expired rows are purged with `SKIP LOCKED`.
- **Cascade & lifecycle cleanup:** Deleting an attachment, item, or user removes DB rows and S3 prefixes; a bucket lifecycle rule expires abandoned `uploads/` objects after 1 day while preserving existing operator rules.

### Full-Stack React UI
- **Item attachments dialog** (`frontend/src/components/Items/ItemAttachments.tsx`): Drag-and-drop or browse upload directly to S3 with live upload progress, WebP thumbnail previews, signed downloads, inline deletion, and error toasts.
- **Typed OpenAPI SDK:** Generated TypeScript client (`AttachmentsService`) synchronized with FastAPI's OpenAPI schema.

### Real-Dependency Testing & CI
- **Backend suite:** Pure unit tests for file processing + real PostgreSQL & real MinIO integration tests split by area (`presign`, `confirm`, `list`, `delete`, `security`, `concurrency`, `failures`) with per-session temporary buckets, lock-waiter checks, and failure injection.
- **Browser E2E suite:** Playwright tests exercising real Chromium uploads directly to MinIO, WebP thumbnail rendering, signed downloads, rejection handling, and deletion.
- **Strict static checks:** `ruff`, `mypy --strict`, `ty`, `biome`, `typos`, and `zizmor`.

## API Overview

All routes are under `/api/v1/items/{id}/attachments` (requires item owner or superuser):

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/` | Create a `pending` attachment and return presigned POST credentials (`5 min` TTL) |
| `POST` | `/{attachment_id}/confirm` | Validate upload, process images, and mark `ready` |
| `GET` | `/` | List `ready` attachments (newest first) with signed download & thumbnail URLs (`10 min` TTL) |
| `DELETE` | `/{attachment_id}` | Delete attachment row and stored S3 objects |

## Quick Start

### Run with Docker Compose

```bash
docker compose up -d --wait db minio
docker compose run --rm backend bash scripts/prestart.sh
docker compose up -d
```

- Web UI: `http://localhost:8000`
- Interactive API docs: `http://localhost:8000/docs`
- MinIO Console: `http://localhost:9001` (`minioadmin` / `changethis`)

### Run Locally (Backend + Frontend)

Requires Docker (for PostgreSQL & MinIO), [`uv`](https://docs.astral.sh/uv/), and [`bun`](https://bun.sh/).

```bash
# 1. Start PostgreSQL and MinIO
docker compose up -d --wait db minio

# 2. Build the frontend bundle served by FastAPI
bun ci && bun run --filter frontend build

# 3. Run migrations, initialize the S3 bucket, and start the backend
cd backend
uv sync
uv run bash scripts/prestart.sh
uv run fastapi dev
```

For frontend hot reload during UI development, run `bun run dev` from the repository root (`http://localhost:5173`).

## Architecture & Documentation

| Path | Description |
| --- | --- |
| [ATTACHMENTS.md](ATTACHMENTS.md) | Full feature reference, error codes, test setup, and known limits |
| [backend/app/core/storage.py](backend/app/core/storage.py) | S3/MinIO wrapper (only module importing `boto3`) |
| [backend/app/attachments/processing.py](backend/app/attachments/processing.py) | Pure validation, filename sanitization, and Pillow image processing |
| [backend/app/attachments/service.py](backend/app/attachments/service.py) | Upload lifecycle, claim state machine, and cascade cleanup |
| [backend/app/api/routes/attachments.py](backend/app/api/routes/attachments.py) | Thin FastAPI routes and HTTP status mapping |
| [frontend/src/components/Items/ItemAttachments.tsx](frontend/src/components/Items/ItemAttachments.tsx) | React upload dialog, progress bar, thumbnails, and actions |
| [prds/001-item-attachments.md](prds/001-item-attachments.md) | Design decisions, system limits, and out-of-scope boundaries |
| [deployment.md](deployment.md) / [deployment-docker-compose.md](deployment-docker-compose.md) | Production deployment (FastAPI Cloud + external S3 or Docker Compose + Traefik) |

## Base Stack & Credits

Built on [`fastapi/full-stack-fastapi-template`](https://github.com/fastapi/full-stack-fastapi-template) (FastAPI, SQLModel, PostgreSQL, React, TypeScript, Vite, Tailwind CSS, shadcn/ui, TanStack Router & Query, Traefik, Playwright).

## License

MIT — see [LICENSE](LICENSE).
