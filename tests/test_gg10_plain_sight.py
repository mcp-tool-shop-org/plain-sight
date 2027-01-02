"""GG10 hardening tests for plain-sight (decompression bomb warning guard, offline CPU-only)."""

from pathlib import Path

import pytest
from PIL import Image

from plain_sight.engine import Florence2Engine


def test_open_image_rejects_decompression_bomb_warning_band(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Images between 1x and 2x MAX_IMAGE_PIXELS emit DecompressionBombWarning, not Error.

    `_open_image` must promote DecompressionBombWarning to an exception so those
    images fail closed instead of bypassing the guard and exhausting memory.
    """
    img_path = tmp_path / "oversized.png"
    Image.new("RGB", (12, 12), color=(10, 20, 30)).save(img_path)

    # 12x12 = 144 pixels sits strictly between 1x (100) and 2x (200) MAX_IMAGE_PIXELS,
    # triggering Pillow's DecompressionBombWarning rather than DecompressionBombError.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(ValueError, match="decompression bomb"):
        Florence2Engine._open_image(img_path)


def test_open_image_accepts_image_within_pixel_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Images within MAX_IMAGE_PIXELS open normally as RGB."""
    img_path = tmp_path / "ok.png"
    Image.new("RGB", (8, 8), color=(40, 50, 60)).save(img_path)

    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with Florence2Engine._open_image(img_path) as opened:
        assert opened.mode == "RGB"
        assert opened.size == (8, 8)
