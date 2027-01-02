"""Wave G7 P2 remediation tests for plain-sight.

Covers:
- [4a033832] Batched caption OOM recovery, adaptive batch shrink, CUDA cache cleanup,
  per-image error isolation, and early generator close cleanup
- [e0c13009] Single-pass batch planning (zero repeat sidecar_path_for / stat scans)
  and single-root resolution per MCP batch
- [bddd86bb] Unified batch planner and canonical manifest builder across CLI & MCP
- [dbcfb0fe], [ce103e0d], [d5852123], [02b64f34], [fd7824db] CI build/audit/site/cov
  and Starlight accessibility contracts.
"""

from __future__ import annotations

import ast
import json
import pathlib
import sys
from types import SimpleNamespace

import pytest
import torch
from PIL import Image

from plain_sight import cli, server, sidecars
from plain_sight.engine import Florence2Engine

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _make_images(tmp_path: pathlib.Path, count: int) -> list[pathlib.Path]:
    paths: list[pathlib.Path] = []
    for i in range(count):
        p = tmp_path / f"img_{i:02d}.png"
        Image.new("RGB", (8 + i, 8)).save(p)
        paths.append(p)
    return paths


class _FaultyBatchAdapter:
    """Fake processor/model allowing controlled batch OOM or per-image errors."""

    def __init__(self, *, fail_batch_oom: bool = False, bad_width: int | None = None):
        self.fail_batch_oom = fail_batch_oom
        self.bad_width = bad_width
        self.batch_sizes: list[int] = []

    def from_pretrained(self, name, **options):
        return self

    def eval(self):
        return self

    def to(self, device):
        return self

    def parameters(self):
        return iter(())

    def __call__(self, *, text, images, padding, return_tensors):
        self.batch_sizes.append(len(images))
        if self.fail_batch_oom and len(images) > 1:
            raise RuntimeError("CUDA out of memory")
        if self.bad_width is not None and any(img.size[0] == self.bad_width for img in images):
            raise ValueError(f"bad image width {self.bad_width}")

        class _Inputs(dict):
            def to(self, device):
                return self

        return _Inputs(tasks=text, pixel_values=torch.ones(len(images)))

    def generate(self, *, tasks, **options):
        return tasks

    def batch_decode(self, rows, **options):
        return rows

    def post_process_generation(self, row, *, task, image_size):
        return {task: f"caption_{image_size[0]}"}


# --------------------------------------------------------------------------- #
# [4a033832] OOM recovery, adaptive batch halving, per-image error isolation
# --------------------------------------------------------------------------- #


def test_batch_oom_recovers_by_clearing_cache_retrying_individually_and_shrinking(
    tmp_path, monkeypatch
):
    adapter = _FaultyBatchAdapter(fail_batch_oom=True)
    monkeypatch.setitem(
        sys.modules,
        "transformers",
        SimpleNamespace(
            AutoProcessor=adapter,
            AutoModelForImageTextToText=adapter,
            __version__="local",
        ),
    )
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "4")
    eng = Florence2Engine(device="cuda", dtype=None)
    cache_clears = []
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: cache_clears.append(1))

    paths = _make_images(tmp_path, 6)
    results = list(eng.captions(paths, "high", None))

    assert results == [f"caption_{8 + i}" for i in range(6)]
    assert len(cache_clears) >= 1
    # First group tried 4 -> OOM -> retried 1,1,1,1 and shrank to 2 -> next group of 2 hit OOM
    # -> retried 1,1 and shrank to 1!
    assert adapter.batch_sizes[0] == 4
    assert adapter.batch_sizes[1:5] == [1, 1, 1, 1]


def test_batch_isolates_single_bad_image_without_failing_healthy_siblings(tmp_path, monkeypatch):
    adapter = _FaultyBatchAdapter(bad_width=9)
    monkeypatch.setitem(
        sys.modules,
        "transformers",
        SimpleNamespace(
            AutoProcessor=adapter,
            AutoModelForImageTextToText=adapter,
            __version__="local",
        ),
    )
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "3")
    eng = Florence2Engine(device="cpu", dtype=None)

    paths = _make_images(tmp_path, 3)  # widths 8, 9 (bad), 10
    results = list(eng.captions(paths, "high", None))

    assert results[0] == "caption_8"
    assert isinstance(results[1], ValueError)
    assert "bad image width 9" in str(results[1])
    assert results[2] == "caption_10"


def test_captions_invalid_batch_size_env_and_early_generator_close(tmp_path, monkeypatch):
    eng = Florence2Engine(device="cpu", dtype=None)
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "not-an-int")
    with pytest.raises(ValueError, match="PLAIN_SIGHT_BATCH_SIZE"):
        eng.captions([], "high", None)

    adapter = _FaultyBatchAdapter()
    monkeypatch.setitem(
        sys.modules,
        "transformers",
        SimpleNamespace(
            AutoProcessor=adapter,
            AutoModelForImageTextToText=adapter,
            __version__="local",
        ),
    )
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "2")
    paths = _make_images(tmp_path, 4)
    gen = eng.captions(paths, "high", None)
    assert next(gen) == "caption_8"
    gen.close()


def test_single_image_oom_clears_cuda_cache_and_yields_exception(tmp_path, monkeypatch):
    eng = Florence2Engine(device="cuda", dtype=None)
    cache_clears = []
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: cache_clears.append(1))
    monkeypatch.setattr(
        eng, "describe", lambda *a, **k: (_ for _ in ()).throw(MemoryError("out of memory"))
    )
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "1")
    paths = _make_images(tmp_path, 1)
    out = list(eng.captions(paths, "high", None))
    assert len(out) == 1 and isinstance(out[0], MemoryError)
    assert len(cache_clears) == 1


# --------------------------------------------------------------------------- #
# [e0c13009] & [bddd86bb] Single-pass batch planning & shared manifest schema
# --------------------------------------------------------------------------- #


def test_cli_batch_scans_sidecar_completion_once_per_image(tmp_path, monkeypatch):
    paths = _make_images(tmp_path, 4)
    (tmp_path / "img_00.txt").write_text("existing", encoding="utf-8")

    stat_calls = 0
    real_complete = sidecars.sidecar_is_complete

    def counting_complete(path):
        nonlocal stat_calls
        stat_calls += 1
        return real_complete(path)

    monkeypatch.setattr(sidecars, "sidecar_is_complete", counting_complete)
    monkeypatch.setattr("plain_sight.cli.Florence2Engine.describe", lambda *a, **k: "cap")
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "1")

    rc = cli.main(["batch", *[str(p) for p in paths]])
    assert rc == 0
    assert stat_calls == len(paths), f"expected 1 stat per image, got {stat_calls}"


def test_mcp_batch_resolves_root_once_and_scans_sidecars_once(tmp_path, monkeypatch):
    paths = _make_images(tmp_path, 4)
    (tmp_path / "img_00.txt").write_text("existing", encoding="utf-8")

    root_calls = 0
    real_root = server._resolve_root

    def counting_root():
        nonlocal root_calls
        root_calls += 1
        return real_root()

    stat_calls = 0
    real_complete = sidecars.sidecar_is_complete

    def counting_complete(path):
        nonlocal stat_calls
        stat_calls += 1
        return real_complete(path)

    monkeypatch.setattr(server, "_resolve_root", counting_root)
    monkeypatch.setattr(sidecars, "sidecar_is_complete", counting_complete)
    monkeypatch.setattr(server.engine, "_model", object())
    monkeypatch.setattr(server.engine, "describe", lambda *a, **k: "cap")
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "1")

    res = server.describe_batch([str(p) for p in paths])
    assert res["described"] == 3
    assert res["skipped_existing"] == 1
    assert root_calls == 1, f"expected 1 root resolution per batch, got {root_calls}"
    assert stat_calls == len(paths), f"expected 1 stat per image, got {stat_calls}"


def test_plan_batch_and_manifest_collision_helpers(tmp_path):
    paths = _make_images(tmp_path, 2)
    plan = sidecars.plan_batch(paths, write_sidecars=True, overwrite=True)
    assert not plan.collisions
    assert plan.would_write == 2 and plan.would_skip == 0
    assert sidecars.manifest_collides_with_plan(tmp_path / "img_00.txt", plan) == (
        tmp_path / "img_00.txt"
    ).resolve()
    assert sidecars.manifest_collides_with_plan(tmp_path / "run.json", plan) is None
    with pytest.raises(ValueError, match="NUL"):
        sidecars.manifest_collides_with_plan("bad\x00.json", plan)

    # Collision short-circuits cleanly without statting
    dup = [tmp_path / "same.png", tmp_path / "same.jpg"]
    clash = sidecars.plan_batch(dup, write_sidecars=True)
    assert len(clash.collisions) == 1
    assert clash.pending == ()


# --------------------------------------------------------------------------- #
# [dbcfb0fe], [ce103e0d], [d5852123], [02b64f34], [fd7824db] CI / site / cov
# --------------------------------------------------------------------------- #


def test_ci_pages_codecov_and_starlight_a11y_contracts():
    ci_text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    pages_text = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    codecov_text = (ROOT / "codecov.yml").read_text(encoding="utf-8")
    astro_cfg = (ROOT / "site" / "astro.config.mjs").read_text(encoding="utf-8")
    css = (ROOT / "site" / "src" / "styles" / "starlight-custom.css").read_text(encoding="utf-8")
    pkg = json.loads((ROOT / "site" / "package.json").read_text(encoding="utf-8"))

    assert "permissions: {}" in ci_text
    assert "continue-on-error: true" not in ci_text
    assert "--cov-fail-under=" in ci_text
    assert "uv build" in ci_text
    assert "pip-audit --strict -s osv --disable-pip" in ci_text
    assert "--ignore-vuln CVE-2026-137940" in ci_text
    assert "GHSA-rr9w-vmjp-9cg9" in ci_text
    assert "site-changes:" in ci_text
    assert "site-check:" in ci_text
    assert "${BASE_SHA}...${HEAD_SHA}" in ci_text

    assert "permissions: {}" in pages_text
    assert "cancel-in-progress: false" in pages_text
    assert "npm audit --audit-level=moderate" in pages_text
    assert "npm run check" in pages_text

    assert "informational: true" not in codecov_text
    assert "target: 85%" in codecov_text

    assert "alt: ''" in astro_cfg
    assert "Search: './src/components/Search.astro'" in astro_cfg
    assert "MarkdownContent: './src/components/MarkdownContent.astro'" in astro_cfg
    assert (ROOT / "site" / "src" / "components" / "Search.astro").is_file()
    assert (ROOT / "site" / "src" / "components" / "MarkdownContent.astro").is_file()
    assert (ROOT / "site" / "src" / "env.d.ts").is_file()
    assert ":root:not([data-theme='light'])" in css
    assert pkg["scripts"]["check"] == "astro check"
    assert "@astrojs/check" in pkg["devDependencies"]
    assert "typescript" in pkg["devDependencies"]


def test_pillow_imagemath_unreachable_for_cve_2026_137940():
    """Lock unreachability of unfixed upstream Pillow CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9)."""
    src_dir = ROOT / "src" / "plain_sight"
    for py_file in sorted(src_dir.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        assert "ImageMath" not in source, f"ImageMath referenced in {py_file}"
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "ImageMath" not in alias.name
            elif isinstance(node, ast.ImportFrom):
                assert "ImageMath" not in (node.module or "")
                for alias in node.names:
                    assert alias.name != "ImageMath"
