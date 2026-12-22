# 003 - Confirm rules

**Status:** done
**Parent PRD:** `prds/001-item-attachments.md`
**Blocked by:** `issues/001-tracer-pdf-upload.md`
**User stories:** 3

## What to build

Complete `service.confirm` as PRD story 3 and *Implementation decisions* describe:
- rejections set `status=rejected` and `rejection_reason`, and delete `uploads/{aid}` (`AttachmentRejected` gives 422);
- repeated confirms on `ready` or `rejected` give the same result;
- a `pending` row older than 1 hour gives `Expired` (410);
- the row is locked with `with_for_update()`.

Add `tests/utils/files.py` with builders for a minimal PDF and a disguised executable. Later issues use it too.

## First path

An executable uploaded as `image/png` is confirmed. The result is 422, a `rejected` row with a reason, and no object in `uploads/`.

## Acceptance criteria

- [x] Confirm with no uploaded object gives 422 with the reason "file not uploaded". The row stays `pending`.
- [x] An executable declared as `image/png` gives 422, `status=rejected` and a `rejection_reason`. `uploads/{aid}` is deleted.
- [x] An allowed type that is different from the declared type (a real JPEG declared as PNG) gives 422 and `rejected`.
- [x] A second confirm on `ready` gives the same 200. On `rejected`, it gives the same 422 with the same reason.
- [x] Confirm on a `pending` row with `created_at` older than 1 hour gives 410.
- [x] Two parallel confirms (threads, separate database sessions) both give 200. There is one final object, and the row is `ready`.
