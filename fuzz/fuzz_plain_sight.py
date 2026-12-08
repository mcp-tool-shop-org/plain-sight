"""Atheris fuzzing harness for plain-sight input validation, sidecar, CLI, and MCP layers.

Strictly CPU-only: never loads Florence-2 weights, touches a GPU, or makes
network calls. Exercises:
- Engine validation (`_validate_detail`, `_validate_max_new_tokens`,
  `_validate_image_path`, `_open_image`, `configure_logging`, `ocr_envelope`)
- Sidecar contract (`compose_caption`, `sidecar_path_for`, `sidecar_is_complete`,
  `find_sidecar_collisions`, `manifest_collides_with_sidecars`,
  `iter_image_files`, `write_sidecar_atomic`, `write_batch_manifest`)
- CLI parser & formatting (`build_parser().parse_args`, `_fmt_eta`, `_plan_counts`)
- MCP validation & error shaping (`_tool_error`, `describe_image`, `read_text`,
  `describe_batch` rejection paths before model load)
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

try:
    import atheris
except ImportError:  # pragma: no cover - native atheris wheel runs on Linux fuzzers
    atheris = None  # type: ignore[assignment]

if atheris is not None:  # pragma: no cover
    with atheris.instrument_imports():
        from fastmcp.exceptions import ToolError

        from plain_sight import server as server_mod
        from plain_sight.cli import _fmt_eta, _plan_counts, build_parser
        from plain_sight.engine import Florence2Engine, configure_logging
        from plain_sight.sidecars import (
            compose_caption,
            find_sidecar_collisions,
            iter_image_files,
            manifest_collides_with_sidecars,
            sidecar_is_complete,
            sidecar_path_for,
            write_batch_manifest,
            write_sidecar_atomic,
        )
else:
    from fastmcp.exceptions import ToolError

    from plain_sight import server as server_mod
    from plain_sight.cli import _fmt_eta, _plan_counts, build_parser
    from plain_sight.engine import Florence2Engine, configure_logging
    from plain_sight.sidecars import (
        compose_caption,
        find_sidecar_collisions,
        iter_image_files,
        manifest_collides_with_sidecars,
        sidecar_is_complete,
        sidecar_path_for,
        write_batch_manifest,
        write_sidecar_atomic,
    )


def _decode_str(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _sanitize_filename(name: str, fallback: str = "sample.png") -> str:
    cleaned = "".join(
        ch for ch in name if ch.isalnum() or ch in ("_", "-", ".")
    ).strip(".")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:48]


def _fuzz_engine_validation(data: bytes) -> None:
    text = _decode_str(data)
    parts = text.split("\x1f")
    detail = parts[0] if parts else ""
    img_path = parts[1] if len(parts) > 1 else text

    engine = Florence2Engine(
        model_id=parts[0][:64] or "florence-community/Florence-2-large",
        device="cpu",
        dtype=parts[2][:32] if len(parts) > 2 else None,
        eager_load=False,
    )
    assert not engine.loaded

    with contextlib.suppress(ValueError):
        Florence2Engine._validate_detail(detail)

    # Exercise max_new_tokens validation with signed ints, bools, strings, None
    token_candidates: list[object] = [None, True, False, text]
    if len(data) >= 4:
        token_candidates.append(struct.unpack("<i", data[:4])[0])
    for candidate in token_candidates:
        with contextlib.suppress(ValueError):
            validated = Florence2Engine._validate_max_new_tokens(candidate)  # type: ignore[arg-type]
            assert 1 <= validated <= 4096

    with contextlib.suppress(ValueError, FileNotFoundError):
        Florence2Engine._validate_image_path(img_path)

    # Provenance & OCR envelope invariants
    prov = engine.output_provenance()
    assert "model_id" in prov
    assert "revision_resolved" in prov
    env = engine.ocr_envelope(text)
    assert env["text"] == text
    assert env["absence_of_text_unreliable"] is True

    # Logging level parsing must never crash and must restore global state
    log = logging.getLogger("plain_sight")
    old_level = log.level
    old_handlers = list(log.handlers)
    old_propagate = log.propagate
    old_env = os.environ.get("PLAIN_SIGHT_LOG_LEVEL")
    try:
        os.environ["PLAIN_SIGHT_LOG_LEVEL"] = detail.replace("\x00", "")[:64]
        lvl = configure_logging(parts[2][:32] if len(parts) > 2 else "WARNING")
        assert isinstance(lvl, int) and not isinstance(lvl, bool)
    finally:
        if old_env is None:
            os.environ.pop("PLAIN_SIGHT_LOG_LEVEL", None)
        else:
            os.environ["PLAIN_SIGHT_LOG_LEVEL"] = old_env
        log.setLevel(old_level)
        for h in list(log.handlers):
            if h not in old_handlers:
                log.removeHandler(h)
        log.propagate = old_propagate


def _fuzz_image_open(data: bytes) -> None:
    with tempfile.TemporaryDirectory(prefix="ps_fuzz_img_") as td:
        candidate = Path(td) / "fuzzed_input.bin"
        candidate.write_bytes(data)
        with contextlib.suppress(ValueError):
            img = Florence2Engine._open_image(candidate)
            try:
                assert img.mode == "RGB"
            finally:
                img.close()


def _fuzz_sidecars(data: bytes) -> None:
    text = _decode_str(data)
    pieces = text.split("\x1f")
    prefix = pieces[0] if len(pieces) > 0 else ""
    caption = pieces[1] if len(pieces) > 1 else text
    suffix = pieces[2] if len(pieces) > 2 else ""

    composed = compose_caption(prefix, caption, suffix)
    assert composed == f"{prefix}{caption}{suffix}"

    raw_paths = [p[:128] for p in pieces[:6]] or [text[:128]]
    for raw in raw_paths:
        with contextlib.suppress(ValueError, OSError):
            sc = sidecar_path_for(raw)
            assert sc.suffix == ".txt"
        assert isinstance(sidecar_is_complete(raw), bool)

    with contextlib.suppress(ValueError, OSError):
        collisions = find_sidecar_collisions(raw_paths)
        for claimants in collisions.values():
            assert len(claimants) >= 2

    with contextlib.suppress(ValueError, OSError):
        manifest_collides_with_sidecars(raw_paths[0], raw_paths)

    with tempfile.TemporaryDirectory(prefix="ps_fuzz_sc_") as td:
        root = Path(td)
        fname = _sanitize_filename(pieces[0] if pieces else "img.png", "img.png")
        img_file = root / fname
        img_file.write_bytes(b"stub")

        expanded = iter_image_files([img_file])
        assert expanded == [img_file]

        sc = sidecar_path_for(img_file)
        assert not sidecar_is_complete(sc)
        write_sidecar_atomic(sc, composed)
        assert sidecar_is_complete(sc) == (len(composed.encode("utf-8")) > 0)
        assert sc.read_bytes().decode("utf-8") == composed

        manifest = root / "manifest.json"
        write_batch_manifest(manifest, {"caption": caption, "count": len(data)})
        loaded = json.loads(manifest.read_text(encoding="utf-8"))
        assert loaded["count"] == len(data)
        assert "created_at" in loaded

        to_write, to_skip = _plan_counts([img_file], None, overwrite=False)
        assert to_write + to_skip == 1


def _fuzz_cli(data: bytes) -> None:
    text = _decode_str(data)
    parser = build_parser()
    raw_tokens = [tok for tok in text.split() if tok][:12]
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        try:
            parser.parse_args(raw_tokens)
        except SystemExit as exc:
            # Studio exit-code canon: --help/--version = 0, usage errors = 1 (never 2)
            assert exc.code in (0, 1), f"Unexpected argparse exit code: {exc.code}"

    # ETA formatter over arbitrary IEEE-754 floats
    if len(data) >= 8:
        (val,) = struct.unpack("<d", data[:8])
        eta = _fmt_eta(val)
        assert isinstance(eta, str) and len(eta) >= 1


def _fuzz_mcp_boundaries(data: bytes) -> None:
    text = _decode_str(data)
    parts = text.split("\x1f")
    bad_path = parts[0][:128] if parts else ""
    detail = parts[1][:32] if len(parts) > 1 else "invalid_tier"

    # Error shaping must always return ToolError
    for exc in (
        FileNotFoundError(bad_path),
        ValueError(detail),
        OSError(detail),
        RuntimeError("CUDA out of memory"),
        RuntimeError(text[:64]),
    ):
        err = server_mod._tool_error(exc)
        assert isinstance(err, ToolError)

    # Validation-before-load paths must raise ToolError and never load the model
    if detail not in {"low", "medium", "high"}:
        with contextlib.suppress(ToolError):
            server_mod.describe_image(image_path=bad_path, detail=detail)
            raise AssertionError("Expected ToolError for invalid detail")

    with contextlib.suppress(ToolError):
        server_mod.describe_image(image_path=bad_path, max_new_tokens=0)
        raise AssertionError("Expected ToolError for max_new_tokens=0")

    with contextlib.suppress(ToolError):
        server_mod.read_text(image_path=bad_path, max_new_tokens=-1)
        raise AssertionError("Expected ToolError for max_new_tokens=-1")

    with contextlib.suppress(ToolError):
        server_mod.describe_batch(image_paths=[])
        raise AssertionError("Expected ToolError for empty batch")

    with contextlib.suppress(ToolError):
        server_mod.describe_batch(image_paths=[bad_path], detail="not_a_tier")
        raise AssertionError("Expected ToolError for invalid batch detail")

    # NUL byte path must produce structured ToolError, never raw ValueError
    with contextlib.suppress(ToolError):
        server_mod.describe_image(image_path=f"{bad_path}\x00.png")
        raise AssertionError("Expected ToolError for NUL byte image_path")

    with contextlib.suppress(ToolError):
        server_mod.read_text(image_path=f"{bad_path}\x00.png")
        raise AssertionError("Expected ToolError for NUL byte read_text image_path")

    assert not server_mod.engine.loaded


def TestOneInput(data: bytes) -> None:
    """Atheris entry point — dispatches across all CPU-safe plain-sight surfaces."""
    if not data:
        _fuzz_engine_validation(b"")
        _fuzz_sidecars(b"")
        _fuzz_cli(b"")
        _fuzz_mcp_boundaries(b"")
        return

    selector = data[0] % 5
    payload = data[1:]
    if selector == 0:
        _fuzz_engine_validation(payload)
    elif selector == 1:
        _fuzz_image_open(payload)
    elif selector == 2:
        _fuzz_sidecars(payload)
    elif selector == 3:
        _fuzz_cli(payload)
    else:
        _fuzz_mcp_boundaries(payload)


def main() -> None:  # pragma: no cover
    if atheris is None:
        raise SystemExit("atheris is required to run continuous fuzzing")
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":  # pragma: no cover
    main()
