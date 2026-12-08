"""Deterministic corpus & regression tests for the Atheris fuzz harness.

Runs on every platform (Windows/Linux/macOS) without requiring the native
``atheris`` wheel, strictly on CPU with zero model downloads.
"""

from __future__ import annotations

import io
import math
import random
import struct
from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError
from PIL import Image

from fuzz.fuzz_plain_sight import TestOneInput
from plain_sight import server as server_mod
from plain_sight.cli import _fmt_eta
from plain_sight.engine import Florence2Engine
from plain_sight.sidecars import (
    iter_image_files,
    manifest_collides_with_sidecars,
    sidecar_is_complete,
    sidecar_path_for,
)

# Deterministic seed corpus covering every selector branch (0..4) and edge cases
SEED_CORPUS: list[bytes] = [
    b"",
    # Selector 0: engine validation & logging
    b"\x00",
    b"\x00ultra\x1f/nonexistent/img.png\x1fDEBUG",
    b"\x00high\x1fbad\x00path.png\x1ffloat16",
    b"\x00low\x1f\x1f__class__",
    b"\x00\xff\xff\xff\xff\x1f" + b"a" * 500,
    # Selector 1: image open (empty, garbage, truncated PNG/JPEG/GIF/TIFF/BMP)
    b"\x01",
    b"\x01not an image at all",
    b"\x01\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01",
    b"\x01\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01",
    b"\x01GIF89a\xff\xff\xff\xff\x00\x00\x00",
    b"\x01II*\x00\x08\x00\x00\x00\xff\xff",
    b"\x01BM\x00\x00\x00\x00\x00\x00\x00\x00",
    # Selector 2: sidecars, collisions, atomic writes, manifest
    b"\x02",
    b"\x02prefix, \x1fcaption body\x1f suffix",
    b"\x02\x1f\x1f",
    b"\x02.\x1f..\x1f/\x1fa\x00b.png",
    b"\x02img.png\x1fimg.jpg\x1fimg.webp",
    # Selector 3: CLI parser & _fmt_eta
    b"\x03",
    b"\x03describe img.png --detail high --json",
    b"\x03batch dir1 dir2 --prefix p --dry-run",
    b"\x03--help",
    b"\x03--version",
    b"\x03unknown-subcommand --bogus",
    b"\x03" + struct.pack("<d", float("nan")),
    b"\x03" + struct.pack("<d", float("inf")),
    b"\x03" + struct.pack("<d", float("-inf")),
    b"\x03" + struct.pack("<d", 1e308),
    b"\x03" + struct.pack("<d", -42.5),
    # Selector 4: MCP validation & error shaping
    b"\x04",
    b"\x04/missing/img.png\x1fultra",
    b"\x04img\x00bad.png\x1fhigh",
    b"\x04\x1f",
]


def _make_valid_png_bytes() -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", (4, 4), color=(12, 34, 56)) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


class TestFuzzCorpus:
    @pytest.mark.parametrize("payload", SEED_CORPUS)
    def test_seed_corpus_does_not_crash(self, payload: bytes) -> None:
        TestOneInput(payload)

    def test_valid_png_through_image_open_selector(self) -> None:
        TestOneInput(b"\x01" + _make_valid_png_bytes())

    def test_deterministic_prng_fuzz_smoke(self) -> None:
        rng = random.Random(20261208)
        for _ in range(150):
            length = rng.randint(0, 128)
            sample = bytes(rng.getrandbits(8) for _ in range(length))
            TestOneInput(sample)


class TestFuzzRegressions:
    """Explicit regressions for bugs uncovered during fuzz-boundary hardening."""

    def test_open_image_closes_file_handle_cleanly(self, tmp_path: Path) -> None:
        img_path = tmp_path / "clean.png"
        img_path.write_bytes(_make_valid_png_bytes())
        img = Florence2Engine._open_image(img_path)
        try:
            assert img.mode == "RGB"
            assert img.size == (4, 4)
        finally:
            img.close()

    def test_validate_image_path_rejects_empty_and_nul(self) -> None:
        with pytest.raises(ValueError, match="Invalid image path"):
            Florence2Engine._validate_image_path("")
        with pytest.raises(ValueError, match="Invalid image path"):
            Florence2Engine._validate_image_path("img\x00.png")

    def test_sidecar_helpers_handle_nul_and_empty_stem(self) -> None:
        assert sidecar_is_complete("bad\x00path.txt") is False
        with pytest.raises(ValueError, match="NUL"):
            sidecar_path_for("bad\x00img.png")
        with pytest.raises(ValueError, match="NUL"):
            sidecar_path_for("good.png", out_dir="bad\x00dir")
        with pytest.raises(ValueError, match="stem"):
            sidecar_path_for("")
        with pytest.raises(ValueError, match="stem"):
            sidecar_path_for(".")
        with pytest.raises(ValueError, match="NUL"):
            manifest_collides_with_sidecars("bad\x00.json", ["a.png"])
        with pytest.raises(ValueError, match="NUL"):
            iter_image_files(["bad\x00.png"])

    def test_mcp_tools_return_structured_tool_error_on_nul_or_bad_paths(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(ToolError, match="Invalid"):
            server_mod.describe_image("bad\x00.png")
        with pytest.raises(ToolError, match="Invalid"):
            server_mod.read_text("bad\x00.png")
        with pytest.raises(ToolError, match="Invalid"):
            server_mod.describe_batch(["bad\x00.png"])
        with pytest.raises(ToolError, match="Invalid"):
            server_mod.describe_batch([str(tmp_path / "a.png")], out_dir="bad\x00dir")
        with pytest.raises(ToolError, match="Invalid"):
            server_mod.describe_batch([str(tmp_path / "a.png")], manifest_path="bad\x00.json")

        # out_dir pointing to an existing regular file must raise ToolError, not raw FileExistsError
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("file", encoding="utf-8")
        with pytest.raises(ToolError, match="Invalid path or I/O error"):
            server_mod.describe_batch([str(tmp_path / "a.png")], out_dir=str(blocker))
        assert not server_mod.engine.loaded

    def test_fmt_eta_handles_non_finite_values(self) -> None:
        assert _fmt_eta(math.nan) == "?"
        assert _fmt_eta(math.inf) == "?"
        assert _fmt_eta(-math.inf) == "?"
        assert _fmt_eta(0.0) == "?"
        assert _fmt_eta(-5.0) == "?"
        assert _fmt_eta(45.0) == "45s"
        assert _fmt_eta(125.0) == "2m 05s"
        assert _fmt_eta(3665.0) == "1h 01m"
