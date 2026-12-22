# 002 - Presign rules

**Status:** done
**Parent PRD:** `prds/001-item-attachments.md`
**Blocked by:** `issues/001-tracer-pdf-upload.md`
**User stories:** 2

## What to build

Add the rules of PRD story 2 to `service.create_upload` and the presign route:
- an allowlist for the declared `content_type`;
- `processing.sanitize_filename`;
- the `ATTACHMENT_MAX_PER_ITEM` limit (the `LimitReached` exception gives 409);
- deletion of the item's `pending` rows that are older than 1 hour, before the count.

Use real MinIO tests to show that the presigned POST policy rejects a wrong size and a wrong `Content-Type`.

## First path

There are 20 new `pending` rows on an item. The 21st presign on the item gives 409.

## Acceptance criteria

- [x] An upload of `ATTACHMENT_MAX_BYTES + 1` bytes: MinIO gives 4xx, and the object is not in the bucket.
- [x] An upload with a `Content-Type` that is different from the signed one: MinIO gives 4xx.
- [x] A `content_type` that is not on the allowlist gives 422, and no row is created.
- [x] `sanitize_filename` (unit test): `../../etc/passwd` becomes `passwd`, `C:\x\y.png` becomes `y.png`, control characters are removed, a name longer than 255 is cut, an empty string becomes `file`.
- [x] The S3 key in `fields["key"]` is only `uploads/<uuid>`. It never contains the file name.
- [x] When there are 20 `ready` or unexpired `pending` attachments, the next presign gives 409.
- [x] `pending` rows with `created_at` older than 1 hour are deleted at a new presign and do not count toward the limit.
