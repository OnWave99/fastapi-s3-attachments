# 004 - Image processing

**Status:** done
**Parent PRD:** `prds/001-item-attachments.md`
**Blocked by:** `issues/001-tracer-pdf-upload.md`, `issues/003-confirm-rules.md`
**User stories:** 4

## What to build

Extend `processing.process_upload` to JPEG, PNG, WebP and GIF, as PRD *Implementation decisions* describes:
- check the pixel count from the header before decoding (limit 40 MP);
- `exif_transpose`, then re-encode with no EXIF;
- keep an animated GIF byte for byte;
- make a WebP thumbnail of 256 px or less.

`service.confirm` writes `thumb.webp` and sets `has_thumbnail`. Add the image builders to `tests/utils/files.py`. Most tests are unit tests on `process_upload` (bytes in, bytes out). Add one integration test through confirm.

## First path

A JPEG with EXIF GPS is uploaded and confirmed. The stored original has no EXIF, and `thumb.webp` exists.

## Acceptance criteria

- [x] A JPEG with EXIF (GPS and orientation 6) gives an original with no EXIF, with width and height swapped correctly.
- [x] JPEG, PNG and WebP give a `thumb.webp` with the longest side 256 px or less and the same aspect ratio (±1 px).
- [x] An animated GIF gives an original that is byte for byte the input, and a thumbnail from the first frame.
- [x] An image larger than 40 MP (small on disk) raises `AttachmentRejected` with no pixel decoding. Through the API, it gives 422 and `rejected`.
- [x] A truncated image raises `AttachmentRejected`. Through the API, it gives 422.
- [x] Integration: confirm on a JPEG gives `has_thumbnail=true`, and the `original` and `thumb.webp` objects exist.
- [x] A PDF has no thumbnail (`has_thumbnail=false`).
