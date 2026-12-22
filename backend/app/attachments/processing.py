"""Upload checks and image processing. Bytes in, bytes out. No S3 and no database."""

import io
import re
import unicodedata
from dataclasses import dataclass

import filetype
from PIL import Image, ImageOps, UnidentifiedImageError


class AttachmentRejected(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ProcessedFile:
    content_type: str
    original: bytes
    thumbnail: bytes | None = None


# Types that a client can declare at presign time.
ALLOWED_CONTENT_TYPES = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif", "application/pdf"}
)

MAX_IMAGE_PIXELS = 40_000_000
THUMBNAIL_SIZE = (256, 256)
_IMAGE_FORMATS = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
    "image/gif": "GIF",
}

# Pillow warns above this value and fails above 2x. _process_image checks first.
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

_MAX_FILENAME_LENGTH = 255
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")  # C0, DEL and C1


def sanitize_filename(name: str) -> str:
    """Reduce a name from the client to a safe base name. Max 255 characters, never empty."""
    base = re.split(r"[\\/]", name)[-1]
    base = _CONTROL_CHARS.sub("", base)
    # Invisible format characters (BiDi overrides, zero-width) can hide the real
    # extension. For example, "poza\u202egpj.exe" shows as "pozaexe.jpg".
    base = "".join(c for c in base if unicodedata.category(c) != "Cf").strip()
    if base in (".", ".."):
        base = ""
    # Quotes and semicolons break header parameters, such as Content-Disposition.
    base = base.replace('"', "_").replace(";", "_")
    return base[:_MAX_FILENAME_LENGTH] or "file"


def process_upload(data: bytes, declared_content_type: str) -> ProcessedFile:
    kind = filetype.guess(data)
    detected = kind.mime if kind is not None else None
    if detected not in ALLOWED_CONTENT_TYPES:
        raise AttachmentRejected("file type not allowed")
    if detected != declared_content_type:
        raise AttachmentRejected("file type does not match declared content type")
    if detected == "application/pdf":
        return ProcessedFile(content_type=detected, original=data)
    return _process_image(data, detected)


def _process_image(data: bytes, content_type: str) -> ProcessedFile:
    try:
        # Use only the decoder of the detected type. A file with JPEG magic bytes
        # must not get to PhotoCD, TGA or other decoders that are not allowed.
        # The JPEG decoder also opens camera MPO files.
        fmt = _IMAGE_FORMATS[content_type]
        with Image.open(io.BytesIO(data), formats=[fmt]) as img:
            # Only the header is read at this point. No pixel is decoded yet.
            if img.width * img.height > MAX_IMAGE_PIXELS:
                raise AttachmentRejected("image too large")
            # Camera JPEGs often contain a preview or a depth map (MPO). The
            # file is a still photo, so only its first image is kept.
            animated = img.format != "MPO" and bool(getattr(img, "is_animated", False))
            if animated and content_type != "image/gif":
                # Only GIF is kept as it is. Re-encoding other animated
                # formats here can keep their metadata.
                raise AttachmentRejected("animated images are only supported as GIF")
            img.load()  # Raises an error on truncated or damaged data.
            first = ImageOps.exif_transpose(
                img
            )  # Returns a copy with no orientation tag.
            thumbnail = _make_thumbnail(first)
            if animated:
                original = data  # Re-encoding removes the animation.
            else:
                original = _encode_same_format(first, fmt)
    except AttachmentRejected:
        raise
    except Image.DecompressionBombError as e:
        # Pillow stops at 2x MAX_IMAGE_PIXELS, before the check above.
        raise AttachmentRejected("image too large") from e
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        EOFError,
    ) as e:
        raise AttachmentRejected("image is corrupt or cannot be read") from e
    return ProcessedFile(
        content_type=content_type, original=original, thumbnail=thumbnail
    )


def _encode_same_format(img: Image.Image, fmt: str) -> bytes:
    """Re-encode with no EXIF or other metadata."""
    buf = io.BytesIO()
    params: dict[str, object] = {}
    if fmt in ("JPEG", "WEBP"):
        params["quality"] = 90
    if img.info.get("icc_profile"):
        params["icc_profile"] = img.info["icc_profile"]  # Color data, not metadata.
    _drop_metadata(img)
    img.save(buf, format=fmt, **params)
    return buf.getvalue()


def _make_thumbnail(img: Image.Image) -> bytes:
    thumb = img.copy()
    _drop_metadata(thumb)
    thumb.thumbnail(THUMBNAIL_SIZE)
    if thumb.mode not in ("RGB", "RGBA"):
        has_alpha = thumb.mode in ("LA", "PA") or "transparency" in thumb.info
        thumb = thumb.convert("RGBA" if has_alpha else "RGB")
    buf = io.BytesIO()
    thumb.save(buf, format="WEBP", quality=80)
    return buf.getvalue()


def _drop_metadata(img: Image.Image) -> None:
    """Keep only the data that rendering needs. Some encoders, such as GIF,
    write all that is left in `info`."""
    img.info = {k: v for k, v in img.info.items() if k == "transparency"}
