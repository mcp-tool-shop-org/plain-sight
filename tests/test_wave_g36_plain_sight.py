"""Wave G36 regression tests for EXIF orientation, collision normalization, post-processing isolation, and empty-caption guard."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import torch
from PIL import Image

from plain_sight import cli, server
from plain_sight.engine import Florence2Engine
from plain_sight.sidecars import (
    find_sidecar_collisions,
    manifest_collides_with_plan,
    manifest_collides_with_sidecars,
    plan_batch,
)


def test_open_image_applies_exif_orientation(tmp_path: Path) -> None:
    # Create a 12x6 horizontal image tagged with EXIF Orientation=6 (90° CW -> 6x12 upright).
    img = Image.new("RGB", (12, 6), color=(200, 40, 20))
    exif = Image.Exif()
    exif[274] = 6  # Orientation: Rotate 90 CW
    path = tmp_path / "rotated.jpg"
    img.save(path, format="JPEG", exif=exif.tobytes())

    opened = Florence2Engine._open_image(path)
    try:
        assert opened.size == (6, 12)
        assert opened.mode == "RGB"
    finally:
        opened.close()


def test_sidecar_collisions_normalize_relative_and_case_clashes(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    a = sub / "Photo.png"
    b = sub / "photo.jpg"
    a.write_bytes(b"a")
    b.write_bytes(b"b")

    # Case-only stem collision caught across platforms (including case-sensitive filesystems).
    collisions = find_sidecar_collisions([a, b])
    assert len(collisions) == 1
    assert len(next(iter(collisions.values()))) == 2

    plan = plan_batch([a, b], write_sidecars=True)
    assert len(plan.collisions) == 1
    assert plan.pending == ()

    # Unresolved relative path alias (`sub/./item.png` vs `sub/item.jpg`) is caught.
    c = tmp_path / "sub" / "." / "item.png"
    d = sub / "item.jpg"
    plan_rel = plan_batch([c, d], write_sidecars=True)
    assert len(plan_rel.collisions) == 1

    # Manifest collision check is also case-insensitive on the normalized filename.
    single = sub / "Unique.png"
    assert manifest_collides_with_sidecars(sub / "unique.txt", [single]) is not None
    single_plan = plan_batch([single], write_sidecars=True)
    assert manifest_collides_with_plan(sub / "unique.txt", single_plan) is not None


class _FlakyPostProcessAdapter:
    def __init__(
        self, *, empty_for_width: int | None = None, bad_post_width: int | None = None
    ):
        self.empty_for_width = empty_for_width
        self.bad_post_width = bad_post_width

    def from_pretrained(self, name, **options):
        return self

    def eval(self):
        return self

    def to(self, device):
        return self

    def parameters(self):
        return iter(())

    def __call__(self, *, text, images, padding, return_tensors):
        class _Inputs(dict):
            def to(self, _device):
                return self

        return _Inputs(tasks=text, pixel_values=torch.ones(len(images)))

    def generate(self, *, tasks, **options):
        return tasks

    def batch_decode(self, rows, **options):
        return rows

    def post_process_generation(self, row, *, task, image_size):
        if self.bad_post_width is not None and image_size[0] == self.bad_post_width:
            return "not-a-dict"
        if self.empty_for_width is not None and image_size[0] == self.empty_for_width:
            return {task: "   "}
        return {task: f"caption w={image_size[0]}"}


def test_post_process_error_isolated_and_empty_caption_refuses_zero_byte_sidecar(
    tmp_path: Path, monkeypatch
) -> None:
    p1 = tmp_path / "good.png"
    p2 = tmp_path / "bad_post.png"
    p3 = tmp_path / "empty.png"
    Image.new("RGB", (4, 4)).save(p1)
    Image.new("RGB", (5, 4)).save(p2)
    Image.new("RGB", (6, 4)).save(p3)

    adapter = _FlakyPostProcessAdapter(empty_for_width=6, bad_post_width=5)
    monkeypatch.setitem(
        sys.modules,
        "transformers",
        SimpleNamespace(
            AutoProcessor=adapter,
            AutoModelForImageTextToText=adapter,
            __version__="local",
        ),
    )
    monkeypatch.setattr(
        server, "engine", Florence2Engine(device="cpu", dtype="float32", revision=" ")
    )
    monkeypatch.setenv("PLAIN_SIGHT_DEVICE", "cpu")
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "3")

    res = server.describe_batch([str(p1), str(p2), str(p3)], write_sidecars=True)
    # good.png succeeds; bad_post.png (non-dict post-process) and empty.png (0-byte caption) fail isolated.
    assert res["described"] == 1
    assert res["errors"] == 2
    assert (tmp_path / "good.txt").read_text(encoding="utf-8") == "caption w=4"
    assert not (tmp_path / "bad_post.txt").exists()
    assert not (tmp_path / "empty.txt").exists()

    # CLI batch refuses writing a 0-byte sidecar for empty captions as well.
    rc = cli.main(["batch", str(p3)])
    assert rc != 0 or not (tmp_path / "empty.txt").exists()
    assert not (tmp_path / "empty.txt").exists()
