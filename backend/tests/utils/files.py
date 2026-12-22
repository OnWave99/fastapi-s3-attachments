"""Builders for test files. Code makes the files, so no binary fixtures are in the repo."""

import io
from typing import Any

from PIL import Image, ImageCms, PngImagePlugin


def make_pdf() -> bytes:
    return (
        b"%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 10 10]>>endobj\n"
        b"trailer<</Root 1 0 R>>\n"
        b"%%EOF\n"
    )


def make_executable() -> bytes:
    """Minimal ELF header followed by padding: an executable, not an allowed type."""
    return b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 56


def _encode(img: Image.Image, fmt: str, **kwargs: Any) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


def _gradient(width: int, height: int) -> Image.Image:
    """An image with detail, so that lossy re-encoding and resizing act as on real photos."""
    img = Image.new("RGB", (width, height))
    img.putdata(
        [
            ((x * 255) // width, (y * 255) // height, 128)
            for y in range(height)
            for x in range(width)
        ]
    )
    return img


def make_jpeg(width: int = 64, height: int = 32) -> bytes:
    """A real, decodable JPEG without EXIF."""
    return _encode(_gradient(width, height), "JPEG")


def make_jpeg_with_exif(
    width: int = 400, height: int = 200, orientation: int = 6
) -> bytes:
    """JPEG as stored (width x height) with GPS + Orientation EXIF tags."""
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = "TestCam"  # Make
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (44.0, 26.0, 0.0)
    gps[3] = "E"
    gps[4] = (26.0, 6.0, 0.0)
    return _encode(_gradient(width, height), "JPEG", exif=exif)


def make_png(width: int = 600, height: int = 300) -> bytes:
    return _encode(_gradient(width, height), "PNG")


def make_webp(width: int = 300, height: int = 600) -> bytes:
    return _encode(_gradient(width, height), "WEBP")


def make_animated_gif() -> bytes:
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    frames = [Image.new("RGB", (40, 20), color=c) for c in colors]
    return _encode(
        frames[0], "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0
    )


def make_animated_webp_with_exif() -> bytes:
    """Animated WebP (3 frames) carrying Make + GPS EXIF."""
    exif = Image.Exif()
    exif[0x010F] = "TestCam"
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (44.0, 26.0, 0.0)
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    frames = [Image.new("RGB", (40, 20), color=c) for c in colors]
    return _encode(
        frames[0],
        "WEBP",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
        exif=exif,
    )


def make_pixel_bomb(width: int = 10000, height: int = 5000) -> bytes:
    """PNG over 40 MP (50 MP by default) that is only a few KB on disk."""
    return _encode(Image.new("1", (width, height)), "PNG", optimize=True)


def make_truncated_jpeg() -> bytes:
    data = make_jpeg(400, 400)
    return data[: len(data) // 2]


# Markers planted in metadata, so tests can grep the processed bytes for them.
EXIF_MARKER = b"TestCam"
XMP_MARKER = b"geo:lat=44.4"
TEXT_MARKER = b"secret-note"


def _gps_exif() -> Image.Exif:
    exif = Image.Exif()
    exif[0x010F] = EXIF_MARKER.decode()  # Make
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (44.0, 26.0, 0.0)
    gps[3] = "E"
    gps[4] = (26.0, 6.0, 0.0)
    return exif


def make_image_with_metadata(fmt: str) -> bytes:
    """Still JPEG/PNG/WebP carrying GPS EXIF, XMP and (where the format has one)
    a free-text comment."""
    img = _gradient(64, 32)
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/">' + XMP_MARKER + b"</x:xmpmeta>"
    if fmt == "JPEG":
        return _encode(img, fmt, exif=_gps_exif(), xmp=xmp, comment=TEXT_MARKER)
    if fmt == "PNG":
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", TEXT_MARKER.decode())
        info.add_itxt("XML:com.adobe.xmp", xmp.decode())
        return _encode(img, fmt, exif=_gps_exif(), pnginfo=info)
    return _encode(img, fmt, exif=_gps_exif(), xmp=xmp)


def make_mpo_jpeg(width: int = 400, height: int = 200) -> bytes:
    """A JPEG as many cameras and phones write it: the photo (with GPS EXIF) plus a
    second image (preview, depth or gain map) in an MPF segment. Pillow reads it
    as MPO with two frames."""
    return _encode(
        _gradient(width, height),
        "MPO",
        save_all=True,
        append_images=[_gradient(width // 4, height // 4)],
        exif=_gps_exif(),
    )


def make_image_with_icc(fmt: str) -> tuple[bytes, bytes]:
    """An image with an embedded ICC color profile; returns (file, profile)."""
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    return _encode(_gradient(64, 32), fmt, icc_profile=profile), profile


def make_photocd_with_jpeg_magic() -> bytes:
    """Starts with the JPEG magic bytes, so a magic-byte allowlist sees image/jpeg.
    The layout is a Kodak PhotoCD file. If Pillow can use all decoders, its PCD
    decoder opens the file after the JPEG decoder fails."""
    data = bytearray(b"\xff\xd8\xff" + b"\x00" * (96 * 2048 + 768 * 512 * 3 // 2))
    data[2048 : 2048 + 7] = b"PCD_IPI"
    return bytes(data)
