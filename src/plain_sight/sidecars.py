"""
Sidecar + template helpers — the training-data contract, pure stdlib.

These functions define the caption-file conventions plain-sight guarantees:

  - EXACT basename pairing: ``img_0042.png`` → ``img_0042.txt`` (no counter
    suffix — this is the local advantage over the Comfy Cloud SaveText node,
    which appends ``_00001``).
  - BARE concatenation: ``prefix + caption + suffix`` with no injected
    delimiter (mirrors the verified cloud graph: delimiter=""). If you want
    ``"trigger, caption"``, put the comma-space in the prefix yourself.

Kept free of torch/PIL imports so the contract is testable without a model.
"""

import dataclasses
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

# Extensions treated as images when expanding directories.
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}


def compose_caption(prefix: str, caption: str, suffix: str) -> str:
    """Bare concatenation — no delimiter is ever injected."""
    return f"{prefix}{caption}{suffix}"


def sidecar_path_for(image_path: str | Path, out_dir: str | Path | None = None) -> Path:
    """The ``.txt`` sidecar path for an image: same stem, ``.txt`` extension.

    With ``out_dir`` the sidecar lands there (created by the writer, not
    here); otherwise it sits next to the image.
    """
    if "\x00" in str(image_path):
        raise ValueError("Image path must not contain NUL bytes")
    if out_dir is not None and "\x00" in str(out_dir):
        raise ValueError("Output directory must not contain NUL bytes")
    image = Path(image_path)
    if not image.name or not image.stem:
        raise ValueError(f"Image path has no filename stem: {image_path!r}")
    name = image.stem + ".txt"
    if out_dir is not None:
        return Path(out_dir) / name
    return image.with_name(name)


def sidecar_is_complete(path: str | Path) -> bool:
    """True only when the sidecar exists and has at least one byte.

    Empty files are leftover from a failed write, not finished captions.
    """
    if "\x00" in str(path):
        return False
    p = Path(path)
    try:
        return p.is_file() and p.stat().st_size > 0
    except (OSError, ValueError):
        return False


def write_sidecar_atomic(path: str | Path, text: str) -> None:
    """Write ``text`` to ``path`` via a same-directory temp + ``os.replace``.

    The final path is never a partial file: interrupt or OSError during the
    temp write leaves the destination untouched and the temp discarded.
    """
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(text.encode("utf-8"))
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _collision_key(path: Path) -> tuple[Path, str]:
    """Normalize a sidecar or manifest path for cross-platform collision detection.

    Resolves relative segments (e.g. ``dir/./a.txt`` vs ``dir/a.txt``) and
    case-folds the filename so case-only stem clashes (``Photo.png`` vs
    ``photo.jpg``) are detected even on case-sensitive filesystems.
    """
    resolved = path.resolve()
    return (resolved.parent, resolved.name.casefold())


def manifest_collides_with_sidecars(
    manifest_path: str | Path,
    images: list[str | Path],
    out_dir: str | Path | None = None,
) -> Path | None:
    """Return the sidecar path that equals ``manifest_path``, else None."""
    if "\x00" in str(manifest_path):
        raise ValueError("Manifest path must not contain NUL bytes")
    target_key = _collision_key(Path(manifest_path))
    for raw in images:
        sidecar = sidecar_path_for(raw, out_dir).resolve()
        if _collision_key(sidecar) == target_key:
            return sidecar
    return None


def write_batch_manifest(path: str | Path, payload: dict) -> None:
    """Write a JSON provenance record atomically. Not a ``.txt`` sidecar.

    Injects ``created_at`` (UTC ISO-8601) if the caller omitted it. That
    timestamp means two runs of the same batch are not byte-identical —
    the captions are; the provenance record is not.
    """
    body = dict(payload)
    body.setdefault("created_at", datetime.now(UTC).isoformat())
    write_sidecar_atomic(path, json.dumps(body, indent=2, default=str) + "\n")


def find_sidecar_collisions(
    images: list[str | Path],
    out_dir: str | Path | None = None,
) -> dict[Path, list[Path]]:
    """Map each contested sidecar path to the images competing for it.

    Only genuinely contested paths appear — a sidecar claimed by exactly one
    image is not in the result. An empty dict means the batch is safe to write.
    """
    groups: dict[tuple[Path, str], tuple[Path, list[Path]]] = {}
    for raw in images:
        image = Path(raw)
        sidecar = sidecar_path_for(image, out_dir)
        key = _collision_key(sidecar)
        if key not in groups:
            groups[key] = (sidecar, [image])
        else:
            groups[key][1].append(image)
    return {
        canonical_path: claimants
        for canonical_path, claimants in groups.values()
        if len(claimants) > 1
    }


@dataclasses.dataclass(frozen=True)
class BatchItem:
    """One planned batch entry with precomputed sidecar path and skip decision."""

    image: Path
    sidecar: Path | None
    skip_existing: bool


@dataclasses.dataclass(frozen=True)
class BatchPlan:
    """Single-pass batch plan: collisions, skip flags, and pending list without repeat scans."""

    items: tuple[BatchItem, ...]
    pending: tuple[Path, ...]
    collisions: dict[Path, list[Path]]
    would_write: int
    would_skip: int


def plan_batch(
    images: list[str | Path],
    out_dir: str | Path | None = None,
    *,
    write_sidecars: bool = True,
    overwrite: bool = False,
) -> BatchPlan:
    """Plan a batch in a single pass over ``images``.

    Computes each sidecar path once, checks for sidecar collisions once (when
    ``write_sidecars`` is True), and stats each sidecar at most once (only when
    ``write_sidecars`` is True and ``overwrite`` is False).
    """
    resolved_pairs: list[tuple[Path, Path | None]] = []
    groups: dict[tuple[Path, str], tuple[Path, list[Path]]] = {}
    for raw in images:
        image = Path(raw)
        sidecar = sidecar_path_for(image, out_dir) if write_sidecars else None
        resolved_pairs.append((image, sidecar))
        if sidecar is not None:
            key = _collision_key(sidecar)
            if key not in groups:
                groups[key] = (sidecar, [image])
            else:
                groups[key][1].append(image)

    collisions = {
        canonical_path: claimants
        for canonical_path, claimants in groups.values()
        if len(claimants) > 1
    }
    if collisions:
        items = tuple(BatchItem(image=img, sidecar=sc, skip_existing=False) for img, sc in resolved_pairs)
        return BatchPlan(
            items=items,
            pending=(),
            collisions=collisions,
            would_write=0,
            would_skip=0,
        )

    items_list: list[BatchItem] = []
    pending_list: list[Path] = []
    would_write = 0
    would_skip = 0
    for image, sidecar in resolved_pairs:
        skip = bool(sidecar is not None and not overwrite and sidecar_is_complete(sidecar))
        items_list.append(BatchItem(image=image, sidecar=sidecar, skip_existing=skip))
        if skip:
            would_skip += 1
        else:
            would_write += 1
            pending_list.append(image)

    return BatchPlan(
        items=tuple(items_list),
        pending=tuple(pending_list),
        collisions={},
        would_write=would_write,
        would_skip=would_skip,
    )


def manifest_collides_with_plan(
    manifest_path: str | Path,
    plan: BatchPlan,
) -> Path | None:
    """Check whether ``manifest_path`` collides with any precomputed sidecar in ``plan``."""
    if "\x00" in str(manifest_path):
        raise ValueError("Manifest path must not contain NUL bytes")
    target_key = _collision_key(Path(manifest_path))
    for item in plan.items:
        if item.sidecar is not None and _collision_key(item.sidecar) == target_key:
            return item.sidecar.resolve()
    return None


def build_batch_manifest_payload(
    info: dict,
    *,
    detail: str,
    max_new_tokens: int,
    prefix: str,
    suffix: str,
    total: int,
    written: int,
    skipped_existing: int,
    failed: int,
    images: list[dict],
) -> dict:
    """Build the canonical batch provenance manifest shared by CLI and MCP surfaces."""
    return {
        "plain_sight_version": info["plain_sight_version"],
        "torch_version": info["torch_version"],
        "transformers_version": info["transformers_version"],
        "model_id": info["model_id"],
        "revision_requested": info["revision_requested"],
        "revision_resolved": info["revision_resolved"],
        "device": info["device"],
        "dtype": info["dtype"],
        "num_beams": info["num_beams"],
        "detail": detail,
        "max_new_tokens": max_new_tokens,
        "prefix": prefix,
        "suffix": suffix,
        "total": total,
        "written": written,
        "skipped_existing": skipped_existing,
        "failed": failed,
        "images": images,
    }


def iter_image_files(paths: list[str | Path]) -> list[Path]:
    """Expand a mixed list of files and directories into a sorted image list.

    Files are passed through regardless of extension (the caller asked for
    them explicitly). Directories are scanned non-recursively for
    ``IMAGE_EXTS`` files. A missing path raises ``FileNotFoundError`` —
    silently skipping typo'd inputs would corrupt dataset runs.
    """
    if not paths:
        raise ValueError("At least one file or directory is required")
    out: list[Path] = []
    for raw in paths:
        if "\x00" in str(raw):
            raise ValueError(f"Invalid path (NUL byte): {raw!r}")
        p = Path(raw)
        try:
            is_file = p.is_file()
            is_dir = p.is_dir()
        except OSError as exc:
            raise ValueError(f"Invalid path: {raw}") from exc
        if is_file:
            out.append(p)
        elif is_dir:
            out.extend(
                child
                for child in sorted(p.iterdir())
                if child.is_file() and child.suffix.lower() in IMAGE_EXTS
            )
        else:
            raise FileNotFoundError(f"Path not found: {raw}")
    return out
