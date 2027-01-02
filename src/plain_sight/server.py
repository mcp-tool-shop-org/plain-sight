"""
plain-sight MCP server — generative image describer.

Exposes Florence-2 as MCP tools: an AI says what it sees. The complement to
ai-eyes-mcp — plain-sight NARRATES (prose, OCR, dataset captions), ai-eyes
MEASURES (scores). Descriptions are generative and can hallucinate detail;
for verifying a specific claim, use a discriminative tool.

Tools:
  describe_image   — one image → prose description (3 detail tiers)
  describe_batch   — N images → .txt caption sidecars (dataset lane)
  read_text        — OCR: extract visible text from an image
  sight_status     — health check (does not trigger model load)
  sight_selftest   — describe bundled reference images, sanity-check output
"""

import logging
import os
import time
from pathlib import Path
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from plain_sight.engine import (
    DEFAULT_CACHE_DIR,
    DEFAULT_DEVICE,
    DEFAULT_DTYPE,
    DEFAULT_MAX_NEW_TOKENS,
    DEFAULT_MODEL_ID,
    DEFAULT_MODEL_REVISION,
    DETAIL_TASKS,
    Florence2Engine,
    configure_logging,
)
from plain_sight.sidecars import (
    IMAGE_EXTS,
    BatchPlan,
    build_batch_manifest_payload,
    compose_caption,
    manifest_collides_with_plan,
    plan_batch,
    write_batch_manifest,
    write_sidecar_atomic,
)

logger = logging.getLogger("plain_sight")

# Logs go to STDERR only: STDOUT is the MCP STDIO protocol channel and must
# never be polluted. Shared setup lives on the engine so the CLI inherits it.
configure_logging()

def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Server + engine setup — constructed at import so sight_status can report
# identity without loading weights. Construction itself never eager-loads
# (import must not die on a bad MODEL_ID). If PLAIN_SIGHT_EAGER_LOAD is
# truthy we then attempt the load in a try: success leaves the model hot;
# failure is stored and surfaced as ToolError on the first tool that needs
# it. sight_status never calls _ensure_model().
# ---------------------------------------------------------------------------

mcp = FastMCP(name="plain-sight")

engine = Florence2Engine(
    model_id=DEFAULT_MODEL_ID,
    revision=DEFAULT_MODEL_REVISION,
    cache_dir=DEFAULT_CACHE_DIR,
    device=DEFAULT_DEVICE,
    dtype=DEFAULT_DTYPE,
    eager_load=False,
)

_eager_load_error: BaseException | None = None
if _env_truthy("PLAIN_SIGHT_EAGER_LOAD"):
    try:
        engine._ensure_loaded()
    except Exception as exc:  # noqa: BLE001 — server import must stay alive
        _eager_load_error = exc
        logger.error("PLAIN_SIGHT_EAGER_LOAD failed at server start: %s", exc)

_HONESTY_GUIDANCE = (
    "Descriptions are GENERATIVE (Florence-2): fluent, usually accurate, but "
    "they can hallucinate detail. For verifying a specific claim about an "
    "image ('does it contain X?'), use ai-eyes-mcp (SigLIP2), which measures "
    "instead of narrating."
)


# ---------------------------------------------------------------------------
# Error mapping — one place so every tool returns the same actionable shape
# ---------------------------------------------------------------------------

def _resolve_root() -> Path:
    root = Path(os.environ.get("PLAIN_SIGHT_ROOT") or os.getcwd()).resolve(strict=True)
    if root == Path(root.anchor) or not root.is_dir():
        raise ValueError("Select a dataset directory and ordinary file names")
    return root


def _inside(path: str | Path, *, root: Path | None = None) -> Path:
    """MCP file access is limited to the operator-selected dataset root."""
    base = root if root is not None else _resolve_root()
    p = Path(path)
    if any(":" in part for part in p.parts if part != p.anchor):
        raise ValueError("Select a dataset directory and ordinary file names")
    candidate = base / p
    if not candidate.is_relative_to(base) or ".." in candidate.parts:
        raise ValueError("Path outside the configured dataset root")
    try:
        resolved = candidate.resolve()
    except RuntimeError as exc:
        raise ValueError("Cannot resolve dataset path") from exc
    if not resolved.is_relative_to(base) or resolved != candidate:
        raise ValueError("Use a direct path inside the configured dataset root")
    return resolved


def _image(path: str, *, root: Path | None = None) -> str:
    resolved = _inside(path, root=root)
    if resolved.suffix.lower() not in IMAGE_EXTS:
        raise ValueError("Expected an image file")
    return str(resolved)


def _tool_error(exc: Exception) -> ToolError:
    """Map an engine exception to a consistent, actionable ToolError."""
    if isinstance(exc, FileNotFoundError):
        return ToolError(f"{exc} — check the path exists and points to a readable image file.")
    if isinstance(exc, ValueError):
        return ToolError(f"Invalid input: {exc}")
    if isinstance(exc, OSError):
        return ToolError(f"Invalid path or I/O error: {exc.strerror or exc}")
    if isinstance(exc, MemoryError) or "out of memory" in str(exc).lower() or exc.__class__.__name__ == "OutOfMemoryError":
        return ToolError(
            "GPU out of memory. Try PLAIN_SIGHT_DTYPE=float16 (halves VRAM), "
            "or PLAIN_SIGHT_DEVICE=cpu."
        )
    logger.debug("unexpected engine error", exc_info=exc)
    return ToolError(
        "Description failed (unexpected internal error). Set "
        "PLAIN_SIGHT_LOG_LEVEL=DEBUG on the server for the full traceback."
    )


def _ensure_model() -> None:
    if engine.loaded:
        return
    if _eager_load_error is not None:
        raise ToolError(
            f"Model not loaded: {_eager_load_error}. "
            "PLAIN_SIGHT_EAGER_LOAD failed at server start. Check "
            "PLAIN_SIGHT_MODEL_ID / PLAIN_SIGHT_MODEL_DIR / PLAIN_SIGHT_DEVICE."
        )
    try:
        engine._ensure_loaded()
    except Exception as e:  # noqa: BLE001 — MCP boundary: structured ToolError
        if isinstance(e, MemoryError) or "out of memory" in str(e).lower() or type(e).__name__ == "OutOfMemoryError":
            raise _tool_error(e) from None
        raise ToolError("Model not loaded. Check the model directory, revision and device.") from None


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool(
    # Pure read: opens one image and returns prose. No subprocess, no file
    # writes/deletes, no temp files. Deterministic decoding -> repeat-safe.
    # Local model + local image path only (no arbitrary URLs/APIs reached).
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def describe_image(
    image_path: Annotated[str, Field(description="Absolute path to the image file")],
    detail: Annotated[str, Field(description="Detail tier: 'low' (one sentence), 'medium' (a few sentences), 'high' (full paragraph — default)")] = "high",
    max_new_tokens: Annotated[int | None, Field(description="Generation length cap (default 1024, max 4096) — raise if a high-detail caption looks truncated")] = None,
) -> dict:
    """Describe an image in prose — an AI says what it sees.

    Uses Florence-2 (MIT-licensed, runs locally) with deterministic decoding:
    the same image at the same tier reproduces the same description.

    Descriptions are generative and can hallucinate detail — for verifying a
    specific claim about the image, prefer ai-eyes-mcp's image_verify.
    """
    t0 = time.perf_counter()
    try:
        engine._validate_detail(detail)
        engine._validate_max_new_tokens(max_new_tokens)
        if not isinstance(image_path, str) or not image_path or "\x00" in image_path:
            raise ValueError(f"Invalid image path: {image_path!r}")
        resolved = _image(image_path)
        engine._validate_image_path(resolved)
    except (ValueError, OSError) as e:
        raise _tool_error(e) from None
    _ensure_model()
    try:
        description = engine.describe(resolved, detail=detail, max_new_tokens=max_new_tokens)
    except Exception as e:  # noqa: BLE001 — MCP boundary: structured ToolError
        raise _tool_error(e) from None

    elapsed = round((time.perf_counter() - t0) * 1000)
    logger.debug("describe_image completed in %.3fs", elapsed / 1000)
    return {
        "description": description,
        "detail": detail,
        "task": DETAIL_TASKS[detail],
        "image_path": resolved,
        "elapsed_ms": elapsed,
        **engine.output_provenance(),
    }


def _validate_batch_request(
    image_paths: list[str],
    *,
    detail: str,
    max_new_tokens: int | None,
    write_sidecars: bool,
    out_dir: str | None,
    overwrite: bool,
    manifest_path: str | None,
) -> tuple[Path, Path | None, Path | None, BatchPlan]:
    try:
        engine._validate_detail(detail)
        engine._validate_max_new_tokens(max_new_tokens)
        root = _resolve_root()
        out_dir_path: Path | None = None
        if out_dir is not None:
            if "\x00" in out_dir:
                raise ValueError("Output directory must not contain NUL bytes")
            out_dir_path = _inside(out_dir, root=root)
        resolved: list[str] = []
        for p in image_paths:
            if not isinstance(p, str) or not p or "\x00" in p:
                raise ValueError(f"Invalid image path: {p!r}")
            resolved.append(_image(p, root=root))
        plan = plan_batch(
            resolved, out_dir_path, write_sidecars=write_sidecars, overwrite=overwrite
        )
    except (ValueError, OSError) as e:
        raise _tool_error(e) from None

    if plan.collisions:
        n = len(plan.collisions)
        lines = [
            (
                f"Sidecar collision: {n} output path"
                f"{'s are' if n != 1 else ' is'} claimed by 2+ images — captioning would "
                "silently mislabel training data. Give the images distinct stems, or drop the "
                "duplicates, then retry."
            )
        ]
        for sidecar, claimants in plan.collisions.items():
            names = ", ".join(str(p) for p in claimants)
            lines.append(f"  {sidecar}  <-  {names}")
        raise ToolError("\n".join(lines))

    try:
        manifest: Path | None = None
        if manifest_path:
            if "\x00" in manifest_path:
                raise ValueError("Manifest path must not contain NUL bytes")
            manifest = _inside(manifest_path, root=root)
        if manifest is not None:
            hit = manifest_collides_with_plan(manifest, plan)
            if hit is not None:
                raise ToolError(
                    f"Manifest path collides with sidecar {hit} — pick a .json path "
                    "that is not a caption sidecar."
                )
            if manifest.suffix.lower() != ".json":
                raise ValueError("Manifest must have a .json extension")
            if manifest.exists():
                raise ValueError("Choose a new manifest path")
        if write_sidecars:
            for item in plan.items:
                if item.sidecar is not None:
                    _inside(item.sidecar, root=root)
        if out_dir_path is not None:
            out_dir_path.mkdir(parents=True, exist_ok=True)
    except (ValueError, OSError) as e:
        raise _tool_error(e) from None

    return root, out_dir_path, manifest, plan


@mcp.tool(
    # Writer: creates .txt sidecars (and an optional JSON manifest), mkdir's
    # out_dir, and can replace existing files (overwrite=True re-captions; the
    # manifest is rewritten with a fresh timestamp each run) -> NOT read-only,
    # may be destructive, not idempotent. Still local-only: local model +
    # caller-supplied local paths, no arbitrary URLs/APIs.
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
def describe_batch(
    image_paths: Annotated[list[str], Field(description="List of absolute image file paths (max 100)")],
    detail: Annotated[str, Field(description="Detail tier: 'low' | 'medium' | 'high' (default)")] = "high",
    prefix: Annotated[str, Field(description="Text prepended to every caption, bare concatenation — include your own separator (e.g. 'mcpt_style, ')")] = "",
    suffix: Annotated[str, Field(description="Text appended to every caption, bare concatenation")] = "",
    write_sidecars: Annotated[bool, Field(description="Write each caption to <image-stem>.txt (exact basename pairing). When false, captions are returned in the response instead")] = True,
    out_dir: Annotated[str | None, Field(description="Directory for sidecar files (created if missing). Default: next to each image")] = None,
    overwrite: Annotated[bool, Field(description="Re-caption images whose sidecar already exists (default false: skip them, so re-runs are idempotent and cheap)")] = False,
    max_new_tokens: Annotated[int | None, Field(description="Generation length cap (default 1024, max 4096)")] = None,
    manifest_path: Annotated[str | None, Field(description="Optional explicit JSON provenance path. Default none — no manifest is written. Refused if it collides with a sidecar.")] = None,
) -> dict:
    """Blocks until every image completes -- roughly 1-2 s per image plus
    ~10-20 s if the model is not yet loaded. Chunk large sets. Existing
    sidecars are skipped unless overwrite=true, so a retry is cheap.

    Caption a batch of images, writing .txt sidecars -- the dataset lane.
    The training-data contract: EXACT basename pairing (img_0042.png ->
    img_0042.txt, no counter suffix) and BARE prefix+caption+suffix
    concatenation (no delimiter injected).
    """
    if not image_paths:
        raise ToolError("At least one image path is required")
    if len(image_paths) > 100:
        raise ToolError("Maximum 100 images per batch")
    t0 = time.perf_counter()
    root, out_dir_path, manifest, plan = _validate_batch_request(
        image_paths,
        detail=detail,
        max_new_tokens=max_new_tokens,
        write_sidecars=write_sidecars,
        out_dir=out_dir,
        overwrite=overwrite,
        manifest_path=manifest_path,
    )
    results: list[dict] = []
    errors: list[dict] = []
    skipped = 0
    image_entries: list[dict] = []

    if plan.pending:
        _ensure_model()
    try:
        captions = engine.captions(plan.pending, detail, max_new_tokens)
    except ValueError as exc:
        raise _tool_error(exc) from None

    for item in plan.items:
        path = str(item.image)
        sidecar = item.sidecar
        if item.skip_existing:
            skipped += 1
            results.append({"path": path, "sidecar": str(sidecar), "skipped_existing": True})
            image_entries.append({"image": path, "sidecar": str(sidecar), "status": "skipped_existing"})
            continue
        try:
            caption = next(captions)
            if isinstance(caption, Exception):
                raise caption
            text = compose_caption(prefix, caption, suffix)
            entry: dict = {"path": path}
            if sidecar is not None:
                if not text.strip():
                    raise ValueError("Model produced an empty caption; refusing to write 0-byte sidecar")
                write_sidecar_atomic(sidecar, text)
                entry["sidecar"] = str(sidecar)
                entry["chars"] = len(text)
                entry["preview"] = text if len(text) <= 80 else text[:79] + "…"
            else:
                entry["caption"] = text
            results.append(entry)
            image_entries.append({
                "image": path,
                "sidecar": str(sidecar) if sidecar is not None else None,
                "status": "written",
            })
        except FileNotFoundError:
            errors.append({"path": path, "error": "not found"})
            image_entries.append({"image": path, "sidecar": str(sidecar) if sidecar else None, "status": "failed"})
        except ValueError as e:
            logger.debug("batch item failed (invalid input): %s", e)
            errors.append({"path": path, "error": "invalid image"})
            image_entries.append({"image": path, "sidecar": str(sidecar) if sidecar else None, "status": "failed"})
        except OSError as e:
            logger.debug("batch item failed (write/IO): %s", e)
            detail_msg = e.strerror or str(e)
            errors.append({
                "path": path,
                "error": f"sidecar write failed (disk/IO): {detail_msg}",
            })
            image_entries.append({"image": path, "sidecar": str(sidecar) if sidecar else None, "status": "failed"})
        except Exception as e:  # noqa: BLE001 — isolate per-item failure in batch
            logger.debug("batch item failed: %s", e)
            errors.append({"path": path, "error": str(_tool_error(e))})
            image_entries.append({"image": path, "sidecar": str(sidecar) if sidecar else None, "status": "failed"})

    if manifest is not None:
        tokens = max_new_tokens if max_new_tokens is not None else DEFAULT_MAX_NEW_TOKENS
        try:
            write_batch_manifest(
                _inside(manifest, root=root),
                build_batch_manifest_payload(
                    engine.status(),
                    detail=detail,
                    max_new_tokens=tokens,
                    prefix=prefix,
                    suffix=suffix,
                    total=len(plan.items),
                    written=len(results) - skipped,
                    skipped_existing=skipped,
                    failed=len(errors),
                    images=image_entries,
                ),
            )
        except (ValueError, OSError) as exc:
            raise ToolError("Cannot write batch manifest. Check the destination and permissions.") from exc

    elapsed = round((time.perf_counter() - t0) * 1000)
    logger.debug("describe_batch completed in %.3fs", elapsed / 1000)
    return {
        "total": len(plan.items),
        "described": len(results) - skipped,
        "skipped_existing": skipped,
        "errors": len(errors),
        "detail": detail,
        "write_sidecars": write_sidecars,
        "out_dir": str(out_dir_path) if out_dir_path else None,
        "manifest": str(manifest) if manifest else None,
        "results": results,
        "error_details": errors if errors else None,
        "elapsed_ms": elapsed,
        **engine.output_provenance(),
    }


@mcp.tool(
    # Pure read: opens one image and returns OCR text. No subprocess, no file
    # writes/deletes, no temp files. Deterministic -> repeat-safe. Local model
    # + local image path only (no arbitrary URLs/APIs reached).
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def read_text(
    image_path: Annotated[str, Field(description="Absolute path to the image file")],
    max_new_tokens: Annotated[int | None, Field(description="Generation length cap (default 1024, max 4096)")] = None,
) -> dict:
    """Extract visible text from an image (Florence-2 <OCR> task).

    Returns the text the model reads off the pixels — signage, UI labels,
    documents. Like all generative output it can misread; treat low-stakes.
    """
    t0 = time.perf_counter()
    try:
        engine._validate_max_new_tokens(max_new_tokens)
        if not isinstance(image_path, str) or not image_path or "\x00" in image_path:
            raise ValueError(f"Invalid image path: {image_path!r}")
        resolved = _image(image_path)
        engine._validate_image_path(resolved)
    except (ValueError, OSError) as e:
        raise _tool_error(e) from None
    _ensure_model()
    try:
        text = engine.ocr(resolved, max_new_tokens=max_new_tokens)
    except Exception as e:  # noqa: BLE001 — MCP boundary: structured ToolError
        raise _tool_error(e) from None

    elapsed = round((time.perf_counter() - t0) * 1000)
    logger.debug("read_text completed in %.3fs", elapsed / 1000)
    return {
        **engine.ocr_envelope(text),
        "image_path": resolved,
        "elapsed_ms": elapsed,
    }


@mcp.tool(
    # Pure read: reports engine/version state. Never loads the model, reads no
    # images, writes/deletes nothing, runs no subprocess, makes no network
    # call. Repeated calls have no effect on the environment.
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def sight_status() -> dict:
    """Check plain-sight server status.

    Returns model info, device, and whether the model is currently loaded.
    The model loads lazily on first tool call — this tool does NOT trigger loading.
    """
    t0 = time.perf_counter()
    result = engine.status()
    if _eager_load_error is not None and not result.get("loaded"):
        result["eager_load_attempted"] = True
        result["eager_load_error"] = str(_eager_load_error)
        result["note"] = (
            f"PLAIN_SIGHT_EAGER_LOAD failed at server start: {_eager_load_error}"
        )
    elif not result.get("loaded"):
        result["note"] = (
            "Model not loaded yet — the first describe/OCR call loads Florence-2 "
            "(~10-20s on GPU; the first-ever call downloads ~1.5 GB). Set "
            "PLAIN_SIGHT_EAGER_LOAD=1 to load at server start instead."
        )
    result["honesty_guidance"] = _HONESTY_GUIDANCE
    result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
    return result


@mcp.tool(
    # Pure read: describes the bundled reference images and returns checks. May
    # load the model (a one-time local weight cache, not user-facing state) but
    # writes no files, deletes nothing, runs no subprocess. Local-only.
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def sight_selftest() -> dict:
    """Self-test: describe the bundled reference images and confirm the
    outputs are sane (non-trivial, on-subject, tier ordering holds) — proves
    the install loaded correctly. Loads the model if it isn't already.

    Returns `{passed, checks: [{name, expected, measured, ok}], model_id,
    device, torch_version, transformers_version}`.
    """
    t0 = time.perf_counter()
    try:
        result = engine.selftest()
    except Exception as e:  # noqa: BLE001 — MCP boundary: structured ToolError
        raise _tool_error(e) from None
    result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    mcp.run()
