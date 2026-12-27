"""Safe image handling: validation, EXIF stripping, re-encoding, hashing."""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from PIL import Image, ImageFilter, ImageOps

from dating_bot.domain.errors import ValidationError

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_DIMENSION = 8000
MAX_OUTPUT_DIMENSION = 1600
_ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}


@dataclass(frozen=True)
class ProcessedImage:
    data: bytes
    content_type: str
    width: int
    height: int
    sha256: str
    perceptual_hash: str


def process_image_bytes(raw: bytes) -> ProcessedImage:
    """Validate and normalise an uploaded image.

    The output is always a freshly encoded JPEG: EXIF/metadata is dropped,
    pixel data is decoded (killing polyglot payloads), and the longest edge
    is capped.  Raises ValidationError with a translatable code on failure.
    """
    if not raw:
        raise ValidationError("photo_empty")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValidationError("photo_too_large")

    try:
        with Image.open(io.BytesIO(raw)) as probe:
            fmt = (probe.format or "").upper()
            if fmt not in _ALLOWED_FORMATS:
                raise ValidationError("photo_invalid_type")
            if probe.width > MAX_DIMENSION or probe.height > MAX_DIMENSION:
                raise ValidationError("photo_too_large")
            probe.load()
            image = ImageOps.exif_transpose(probe).convert("RGB")
    except ValidationError:
        raise
    except Exception:  # noqa: BLE001 - PIL raises a variety of decoding errors; all mean "invalid image"
        raise ValidationError("photo_invalid_type") from None

    if max(image.width, image.height) > MAX_OUTPUT_DIMENSION:
        image.thumbnail((MAX_OUTPUT_DIMENSION, MAX_OUTPUT_DIMENSION), Image.LANCZOS)

    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=82, optimize=True)
    data = buffer.getvalue()

    # 8x8 average hash (duplicate / known-bad signal only; NOT a biometric
    # template — no face embedding is ever computed or stored).
    small = image.convert("L").resize((8, 8), Image.LANCZOS)
    pixels = list(small.get_flattened_data())  # Pillow>=12; getdata removed in 14
    mean = sum(pixels) / len(pixels)
    phash = "".join("1" if px > mean else "0" for px in pixels)
    phash_hex = f"{int(phash, 2):016x}"

    return ProcessedImage(
        data=data,
        content_type="image/jpeg",
        width=image.width,
        height=image.height,
        sha256=hashlib.sha256(data).hexdigest(),
        perceptual_hash=phash_hex,
    )


def blurred_jpeg_bytes(data: bytes, radius: int = 35) -> bytes:
    """Heavily blurred copy used for the photo-consent step."""
    with Image.open(io.BytesIO(data)) as image:
        blurred = image.convert("RGB").filter(ImageFilter.GaussianBlur(radius))
        out = io.BytesIO()
        blurred.save(out, format="JPEG", quality=80, optimize=True)
        return out.getvalue()
