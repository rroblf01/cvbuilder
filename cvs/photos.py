"""
CV photos: extraction from PDF files and validation of uploads.

No imaging library is required:

* JPEG images embedded in a PDF (DCTDecode) are already a valid file.
* Raw RGB / grayscale pixels (FlateDecode) are wrapped into a PNG with a tiny
  encoder (zlib + the PNG chunk format), downscaled by integer subsampling
  when they are large.
* Uploads are resized in the browser (canvas) and only checked here by their
  magic bytes and size.
"""

import logging
import struct
import zlib

logger = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 2 * 1024 * 1024
MAX_SIDE = 600
MIN_SIDE = 90
SIGNATURES = {
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG\r\n\x1a\n": "image/png",
}


def sniff(data: bytes) -> str | None:
    """Content type of a JPEG, PNG or WebP image, or None."""
    for magic, content_type in SIGNATURES.items():
        if data.startswith(magic):
            return content_type
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


def encode_png(width: int, height: int, channels: int, pixels: bytes) -> bytes:
    """8-bit grayscale (1 channel) or RGB (3 channels) pixels to PNG."""
    color_type = {1: 0, 3: 2}[channels]
    stride = width * channels
    rows = b"".join(b"\x00" + pixels[y * stride:(y + 1) * stride] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(rows, 9))
            + _png_chunk(b"IEND", b""))


def downscale(width: int, height: int, channels: int, pixels: bytes, max_side: int = MAX_SIDE):
    """Integer subsampling (nearest neighbour) using C-level slicing; good enough for a CV photo."""
    step = -(-max(width, height) // max_side)  # ceil division
    if step <= 1:
        return width, height, pixels
    new_w, new_h = -(-width // step), -(-height // step)
    stride = width * channels
    out = bytearray(new_w * new_h * channels)
    for y_new, y in enumerate(range(0, height, step)):
        row = pixels[y * stride:(y + 1) * stride]
        base = y_new * new_w * channels
        for c in range(channels):
            out[base + c:base + new_w * channels:channels] = row[c::step * channels][:new_w]
    return new_w, new_h, bytes(out)


def _name(value) -> str:
    if isinstance(value, list):  # [/FlateDecode] or [/DeviceRGB ...]
        value = value[0] if value else ""
    return str(value)


def _image_from_xobject(obj) -> tuple[bytes, str] | None:
    width, height = int(obj.get("/Width", 0)), int(obj.get("/Height", 0))
    if min(width, height) < MIN_SIDE or not 0.6 <= width / height <= 1.6:
        return None
    filters = obj.get("/Filter")
    filters = [_name(f) for f in filters] if isinstance(filters, list) else [_name(filters)]
    if "/DCTDecode" in filters and len(filters) == 1:
        data = obj._data  # the raw JPEG stream
        return (data, "image/jpeg") if sniff(data) == "image/jpeg" else None
    if filters != ["/FlateDecode"] or int(obj.get("/BitsPerComponent", 8)) != 8:
        return None
    channels = {"/DeviceRGB": 3, "/DeviceGray": 1}.get(_name(obj.get("/ColorSpace")))
    if channels is None or width * height * channels > 40_000_000:
        return None
    pixels = obj.get_data()
    if len(pixels) < width * height * channels:
        return None
    width, height, pixels = downscale(width, height, channels, pixels[:width * height * channels])
    return encode_png(width, height, channels, pixels), "image/png"


def _looks_like_photo(pixels_sample: bytes) -> bool:
    """QR codes and logos are almost black and white; photos have many intermediate tones."""
    if not pixels_sample:
        return True
    mid = sum(1 for b in pixels_sample if 40 < b < 215)
    return mid / len(pixels_sample) > 0.3


def extract_photo(reader) -> tuple[bytes, str] | None:
    """The most likely portrait photo of the first page of a PDF, or None."""
    try:
        page = reader.pages[0]
        xobjects = page.get("/Resources", {}).get_object().get("/XObject")
        if not xobjects:
            return None
        candidates = []
        for ref in xobjects.get_object().values():
            obj = ref.get_object()
            if obj.get("/Subtype") != "/Image":
                continue
            score = int(obj.get("/Width", 0)) * int(obj.get("/Height", 0))
            if "/SMask" in obj or "/Mask" in obj:  # transparent images are usually icons or logos
                score //= 4
            candidates.append((score, obj))
        for _, obj in sorted(candidates, key=lambda c: c[0], reverse=True):
            try:
                image = _image_from_xobject(obj)
            except Exception as exc:  # broken image streams must not break the import
                logger.info("Skipping unreadable PDF image: %s", exc)
                continue
            if image is None:
                continue
            if image[1] == "image/png" and not _looks_like_photo(obj.get_data()[:30000:7]):
                continue
            if len(image[0]) <= MAX_PHOTO_BYTES:
                return image
    except Exception as exc:
        logger.info("Photo extraction failed: %s", exc)
    return None
