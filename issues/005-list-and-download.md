# 005 - List and download

**Status:** done
**Parent PRD:** `prds/001-item-attachments.md`
**Blocked by:** `issues/001-tracer-pdf-upload.md`
**User stories:** 5

## What to build

`GET /items/{id}/attachments` through `service.list_ready`. It returns only `ready` attachments, newest `created_at` first, as `AttachmentsPublic`. Each element has a `download_url` (`storage.presign_get` with `Content-Disposition: attachment`) and a `thumbnail_url` when `has_thumbnail` is true. The public client signs the URLs, with a TTL of 10 minutes. See PRD story 5.

## First path

A confirmed PDF is in the list. A download of `download_url` with `httpx` returns the same bytes.

## Acceptance criteria

- [x] The response is `{data, count}` with only `ready` rows (no `pending` or `rejected` rows), newest `created_at` first.
- [x] Fields: `id, filename, content_type, size, created_at, download_url, thumbnail_url`. `thumbnail_url` is `null` when `has_thumbnail=false`.
- [x] `download_url` returns the bytes of the original and `Content-Disposition: attachment; filename="<name>"`.
- [x] The host in the URLs is the host of `S3_PUBLIC_ENDPOINT_URL`. The expiry is 600 s.
- [x] Item does not exist gives 404. Item of another user gives 403. A superuser gets 200.
