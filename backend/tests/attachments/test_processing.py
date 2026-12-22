import io
import unicodedata

import filetype
import pytest
from PIL import Image, ImageFile

from app.attachments.processing import (
    AttachmentRejected,
    process_upload,
    sanitize_filename,
)
from tests.utils.files import (
    EXIF_MARKER,
    TEXT_MARKER,
    XMP_MARKER,
    make_animated_gif,
    make_animated_webp_with_exif,
    make_image_with_icc,
    make_image_with_metadata,
    make_jpeg,
    make_jpeg_with_exif,
    make_mpo_jpeg,
    make_pdf,
    make_photocd_with_jpeg_magic,
    make_pixel_bomb,
    make_png,
    make_truncated_jpeg,
    make_webp,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\x\\y.png", "y.png"),
        ("a\x00b\x1f\x7fc.txt", "abc.txt"),
        ("", "file"),
        ("   ", "file"),
        ("dir/", "file"),
        ("\x00\x01", "file"),
        ("report.pdf", "report.pdf"),
        ('my "best"; doc.pdf', "my _best__ doc.pdf"),
        ("ăîșț.pdf", "ăîșț.pdf"),
    ],
)
def test_sanitize_filename(raw: str, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_sanitize_filename_truncates_to_255() -> None:
    assert len(sanitize_filename("a" * 400 + ".png")) == 255


def _open(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


def test_jpeg_exif_is_stripped_and_orientation_applied() -> None:
    src = make_jpeg_with_exif(400, 200, orientation=6)
    assert len(_open(src).getexif().get_ifd(0x8825)) > 0  # The fixture has GPS data.

    result = process_upload(src, "image/jpeg")

    out = _open(result.original)
    assert out.format == "JPEG"
    assert out.size == (200, 400)  # Rotated: width and height are swapped.
    assert len(out.getexif()) == 0
    assert b"Exif" not in result.original


@pytest.mark.parametrize(
    ("data", "content_type", "size"),
    [
        (make_jpeg(400, 200), "image/jpeg", (400, 200)),
        (make_png(600, 300), "image/png", (600, 300)),
        (make_webp(300, 600), "image/webp", (300, 600)),
        (make_png(100, 50), "image/png", (100, 50)),
    ],
)
def test_thumbnail_is_webp_max_256_and_keeps_aspect(
    data: bytes, content_type: str, size: tuple[int, int]
) -> None:
    result = process_upload(data, content_type)

    assert result.content_type == content_type
    assert result.thumbnail is not None
    thumb = _open(result.thumbnail)
    assert thumb.format == "WEBP"
    assert max(thumb.size) <= 256
    w, h = size
    scale = thumb.size[0] / w
    assert abs(thumb.size[1] - h * scale) <= 1


def test_original_reencoded_in_same_format() -> None:
    assert _open(process_upload(make_png(), "image/png").original).format == "PNG"
    assert _open(process_upload(make_webp(), "image/webp").original).format == "WEBP"


def test_animated_gif_kept_byte_identical_with_first_frame_thumbnail() -> None:
    src = make_animated_gif()

    result = process_upload(src, "image/gif")

    assert result.original == src
    assert result.thumbnail is not None
    thumb = _open(result.thumbnail)
    assert thumb.format == "WEBP"
    pixel = thumb.convert("RGB").getpixel((0, 0))
    assert isinstance(pixel, tuple)
    r, g, b = pixel
    # frame 0 is red; frames 1 and 2 are green and blue
    assert r > 200 and g < 60 and b < 60


def test_animated_webp_is_rejected_because_it_would_keep_exif() -> None:
    with pytest.raises(AttachmentRejected, match="only supported as GIF"):
        process_upload(make_animated_webp_with_exif(), "image/webp")


def test_pdf_has_no_thumbnail() -> None:
    assert process_upload(make_pdf(), "application/pdf").thumbnail is None


def test_pixel_bomb_is_rejected_without_decoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = make_pixel_bomb()
    assert len(src) < 100_000

    def boom(*_: object, **__: object) -> None:
        raise AssertionError("pixels were decoded")

    # ImageFile.load is the real decoder entry point for file-backed images.
    monkeypatch.setattr(ImageFile.ImageFile, "load", boom)
    monkeypatch.setattr(Image.Image, "load", boom)
    with pytest.raises(AttachmentRejected, match="too large"):
        process_upload(src, "image/png")


def test_truncated_image_is_rejected() -> None:
    with pytest.raises(AttachmentRejected):
        process_upload(make_truncated_jpeg(), "image/jpeg")


def test_real_jpeg_declared_as_png_is_a_type_mismatch() -> None:
    with pytest.raises(AttachmentRejected, match="does not match"):
        process_upload(make_jpeg(), "image/png")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "poza\u202egpj.exe",
            "pozagpj.exe",
        ),  # Right-to-left override hides the extension.
        ("a\u200bb\u2066c.pdf", "abc.pdf"),  # Zero-width and isolate marks.
        (".", "file"),
        ("..", "file"),
        ("../..", "file"),
    ],
)
def test_sanitize_filename_strips_invisible_and_dot_names(
    raw: str, expected: str
) -> None:
    assert sanitize_filename(raw) == expected


def test_static_gif_comment_is_not_kept() -> None:
    buf = io.BytesIO()
    Image.new("P", (40, 30)).save(buf, format="GIF", comment=b"secret note")
    assert b"secret note" in buf.getvalue()

    result = process_upload(buf.getvalue(), "image/gif")

    assert b"secret note" not in result.original
    assert "comment" not in _open(result.original).info


def test_jpeg_xmp_metadata_is_not_kept() -> None:
    buf = io.BytesIO()
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/">geo:lat=44.4</x:xmpmeta>'
    Image.new("RGB", (40, 30)).save(buf, format="JPEG", xmp=xmp)
    assert b"geo:lat" in buf.getvalue()

    result = process_upload(buf.getvalue(), "image/jpeg")

    assert b"geo:lat" not in result.original


def test_huge_image_beyond_pillow_limit_is_reported_as_too_large() -> None:
    # 90 MP: above the Pillow limit (2x MAX_IMAGE_PIXELS), but small on disk.
    buf = io.BytesIO()
    Image.new("1", (10_000, 9_000)).save(buf, format="PNG")

    with pytest.raises(AttachmentRejected, match="image too large"):
        process_upload(buf.getvalue(), "image/png")


@pytest.mark.parametrize(
    ("fmt", "content_type"),
    [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp")],
)
def test_still_images_lose_exif_xmp_and_comments_in_original_and_thumbnail(
    fmt: str, content_type: str
) -> None:
    src = make_image_with_metadata(fmt)
    for marker in (EXIF_MARKER, XMP_MARKER):
        assert marker in src  # The fixture contains the metadata.

    result = process_upload(src, content_type)

    assert result.thumbnail is not None
    for blob in (result.original, result.thumbnail):
        for marker in (EXIF_MARKER, XMP_MARKER, TEXT_MARKER):
            assert marker not in blob
    assert len(_open(result.original).getexif()) == 0


def test_jpeg_with_mpf_second_image_is_stored_as_a_clean_still_jpeg() -> None:
    src = make_mpo_jpeg(400, 200)
    assert filetype.guess(src).mime == "image/jpeg"
    assert EXIF_MARKER in src

    result = process_upload(src, "image/jpeg")

    assert result.content_type == "image/jpeg"
    out = _open(result.original)
    assert out.format == "JPEG"
    assert out.size == (400, 200)
    assert len(out.getexif()) == 0
    assert EXIF_MARKER not in result.original
    assert result.thumbnail is not None


def test_only_the_decoder_of_the_detected_type_is_used() -> None:
    src = make_photocd_with_jpeg_magic()
    assert filetype.guess(src).mime == "image/jpeg"
    assert Image.open(io.BytesIO(src)).format == "PCD"

    with pytest.raises(AttachmentRejected):
        process_upload(src, "image/jpeg")


@pytest.mark.parametrize(
    ("fmt", "content_type"),
    [
        ("JPEG", "image/jpeg"),
        ("PNG", "image/png"),
        ("WEBP", "image/webp"),
    ],
)
def test_reencoded_original_keeps_the_icc_color_profile(
    fmt: str, content_type: str
) -> None:
    src, profile = make_image_with_icc(fmt)
    assert _open(src).info.get("icc_profile") == profile

    result = process_upload(src, content_type)

    assert _open(result.original).info.get("icc_profile") == profile


@pytest.mark.parametrize("raw", ["a\x85b.pdf", "a\x9b31mb.pdf"])
def test_sanitize_filename_strips_c1_control_characters(raw: str) -> None:
    clean = sanitize_filename(raw)
    assert not [c for c in clean if unicodedata.category(c) == "Cc"]
