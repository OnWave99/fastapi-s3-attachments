# 006 - Delete and cascade cleanup

**Status:** done
**Parent PRD:** `prds/001-item-attachments.md`
**Blocked by:** `issues/001-tracer-pdf-upload.md`
**User stories:** 6

## What to build

`DELETE /items/{id}/attachments/{aid}` through `service.delete`. `delete_item`, `delete_user` and `delete_user_me` call `service.delete_item_files` after the commit. In `delete_user`, the item IDs are collected before the bulk delete on `Item`. The database change comes first, and the S3 delete is best effort. S3 errors go to the log and are not raised. See PRD story 6.

## First path

A confirmed attachment is deleted with `DELETE .../attachments/{aid}`. The row is deleted, and the prefix `attachments/{item_id}/{aid}/` is empty.

## Acceptance criteria

- [x] `DELETE .../attachments/{aid}` gives 200 `Message`. The row is deleted, and the prefix is empty.
- [x] `DELETE /items/{id}` deletes the attachment rows (CASCADE), and `attachments/{item_id}/` is empty.
- [x] `DELETE /users/{id}` (superuser) and `DELETE /users/me` empty the prefixes of all items of the user.
- [x] When `StorageDep` is replaced by a storage that fails on delete, the response is still a success, the row is deleted, and the error is in the log (`caplog`).
- [x] Item does not exist gives 404. Item of another user gives 403. An `aid` from a different item gives 404.
