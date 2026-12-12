"""Authenticated, bounded thumbnails of immutable local uploads (never URLs)."""
from pathlib import Path
import re
import threading
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import UPLOAD_DIR

# Outside public uploads; routes authorize every read. Source-only variants
# intentionally have no character identity or portrait framing parameters.
PREVIEW_DIR = UPLOAD_DIR.parent / (UPLOAD_DIR.name + "-previews")
MAX_PIXELS = 40_000_000
_lock = threading.Lock()


VARIANTS = {"thumbnail": (160, 160), "preview": (480, 300)}


def preview_file(url: str, variant: str = "preview") -> Path | None:
    if not re.fullmatch(r"/uploads/[a-f0-9]{32}\.(png|jpg|webp)", url):
        return None
    if variant not in VARIANTS:
        return None
    bounds = VARIANTS[variant]
    source = UPLOAD_DIR / url.rsplit("/", 1)[-1]
    target = PREVIEW_DIR / (source.stem + ("" if variant == "preview" else "-thumbnail") + ".webp")
    with _lock:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                if source.is_symlink():
                    return None
                with Image.open(source) as image:
                    if image.width * image.height > MAX_PIXELS:
                        return None
                    image.load()
                    if target.is_file() and not target.is_symlink() and target.stat().st_size <= 2_000_000:
                        try:
                            with Image.open(target) as cached:
                                if cached.format == 'WEBP' and cached.width <= bounds[0] and cached.height <= bounds[1]:
                                    cached.load()
                                    return target
                        except (OSError, ValueError, UnidentifiedImageError):
                            pass
                    image.thumbnail(bounds, Image.Resampling.LANCZOS)
                    thumb = ImageOps.exif_transpose(image).convert("RGB")
                    thumb.thumbnail(bounds, Image.Resampling.LANCZOS)
                    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
                    temporary = target.with_suffix(".tmp")
                    thumb.save(temporary, format="WEBP", quality=72)
                    temporary.replace(target)
            return target
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            return None
