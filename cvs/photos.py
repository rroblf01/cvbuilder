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

MAX_SIDE = 600
# Company logos (overridable from settings with the same names).
LOGO_MAX_BYTES = 300 * 1024
LOGO_MAX_SIDE = 1000
LOGOS_PER_CV = 30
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


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) read from the PNG / JPEG / WebP header, without decoding the image."""
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
            return struct.unpack(">II", data[16:24])
        if data.startswith(b"\xff\xd8"):
            pos = 2
            while pos + 9 < len(data):
                if data[pos] != 0xFF:
                    return None
                marker = data[pos + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # markers without length
                    pos += 2
                    continue
                length = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    height, width = struct.unpack(">HH", data[pos + 5 : pos + 9])
                    return width, height
                pos += 2 + length
            return None
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if chunk == b"VP8 ":
                width, height = struct.unpack("<HH", data[26:30])
                return width & 0x3FFF, height & 0x3FFF
            if chunk == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if chunk == b"VP8X":
                return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    except struct.error, IndexError:
        return None
    return None


def validate_photo(data: bytes, max_bytes: int, max_side: int) -> tuple[str | None, str]:
    """(content_type, error message). The content type is None when the photo is rejected."""
    if not data or len(data) > max_bytes:
        return None, f"La foto debe ocupar menos de {max_bytes // 1024} KB."
    content_type = sniff(data)
    if content_type is None:
        return None, "Sube una imagen JPG, PNG o WebP."
    size = image_size(data)
    if size is None or not (16 <= size[0] <= max_side and 16 <= size[1] <= max_side):
        return None, f"La foto debe medir como mucho {max_side}×{max_side} píxeles."
    return content_type, ""


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


def encode_png(width: int, height: int, channels: int, pixels: bytes) -> bytes:
    """8-bit grayscale (1), grayscale + alpha (2), RGB (3) or RGBA (4) pixels to PNG."""
    color_type = {1: 0, 2: 4, 3: 2, 4: 6}[channels]
    stride = width * channels
    rows = b"".join(b"\x00" + pixels[y * stride : (y + 1) * stride] for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(rows, 9))
        + _png_chunk(b"IEND", b"")
    )


def downscale(width: int, height: int, channels: int, pixels: bytes, max_side: int = MAX_SIDE):
    """Integer subsampling (nearest neighbour) using C-level slicing; good enough for a CV photo."""
    step = -(-max(width, height) // max_side)  # ceil division
    if step <= 1:
        return width, height, pixels
    new_w, new_h = -(-width // step), -(-height // step)
    stride = width * channels
    out = bytearray(new_w * new_h * channels)
    for y_new, y in enumerate(range(0, height, step)):
        row = pixels[y * stride : (y + 1) * stride]
        base = y_new * new_w * channels
        for c in range(channels):
            out[base + c : base + new_w * channels : channels] = row[c :: step * channels][:new_w]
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
    width, height, pixels = downscale(width, height, channels, pixels[: width * height * channels])
    return encode_png(width, height, channels, pixels), "image/png"


def add_alpha(channels: int, pixels: bytes, alpha: bytes) -> bytes:
    """Interleave an alpha plane (one byte per pixel) into gray or RGB pixels."""
    count = len(alpha)
    out = bytearray(count * (channels + 1))
    for c in range(channels):
        out[c :: channels + 1] = pixels[c::channels][:count]
    out[channels :: channels + 1] = alpha
    return bytes(out)


def logo_from_xobject(obj, max_side: int = 256) -> tuple[bytes, str] | None:
    """A small image (company logo) as PNG, keeping its transparency (/SMask), or JPEG as stored."""
    width, height = int(obj.get("/Width", 0)), int(obj.get("/Height", 0))
    if min(width, height) < 8 or width * height > 12_000_000:
        return None
    filters = obj.get("/Filter")
    filters = [_name(f) for f in filters] if isinstance(filters, list) else [_name(filters)]
    if "/DCTDecode" in filters and len(filters) == 1:
        data = obj._data
        return (data, "image/jpeg") if sniff(data) == "image/jpeg" else None
    if filters != ["/FlateDecode"] or int(obj.get("/BitsPerComponent", 8)) != 8:
        return None
    channels = {"/DeviceRGB": 3, "/DeviceGray": 1}.get(_name(obj.get("/ColorSpace")))
    if channels is None:
        return None
    pixels = obj.get_data()[: width * height * channels]
    if len(pixels) < width * height * channels:
        return None
    mask = obj.get("/SMask")
    mask = mask.get_object() if mask is not None else None
    if (
        mask is not None
        and int(mask.get("/Width", 0)) == width
        and int(mask.get("/Height", 0)) == height
        and int(mask.get("/BitsPerComponent", 8)) == 8
    ):
        alpha = mask.get_data()[: width * height]
        if len(alpha) == width * height:
            pixels, channels = add_alpha(channels, pixels, alpha), channels + 1
    width, height, pixels = downscale(width, height, channels, pixels, max_side=max_side)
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
            from django.conf import settings

            if validate_photo(image[0], settings.CV_MAX_PHOTO_BYTES, settings.CV_MAX_PHOTO_SIDE)[0]:
                return image
    except Exception as exc:
        logger.info("Photo extraction failed: %s", exc)
    return None
