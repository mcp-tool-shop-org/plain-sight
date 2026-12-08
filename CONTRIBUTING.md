# Contributing to plain-sight

Thank you for your interest in contributing to **plain-sight**.

## Development Setup

Requirements:
- Python >= 3.11 recommended for development (`uv.lock` targets non-EOL Python)
- [uv](https://docs.astral.sh/uv/) (recommended) or `pip`
- Node >= 22 (for Atlas boundary checks and the Astro `site/` docs)

```bash
# Clone and install locked dependencies (includes pytest, ruff, pip-audit)
git clone https://github.com/mcp-tool-shop-org/plain-sight.git
cd plain-sight
uv sync --frozen --all-extras --dev
```

Alternatively, with `pip`:

```bash
pip install -e ".[dev]"
```

## Testing & Linting

All CI-safe checks run strictly on CPU with zero model downloads and zero network access:

```bash
# Lint with ruff
uv run --frozen ruff check src/ tests/ fuzz/

# Run CI-safe unit, edge-case, and deterministic fuzz-corpus tests with strict warnings
uv run --frozen pytest -W error -m "not dogfood" -v

# Check dependency vulnerabilities against OSV
uv run --frozen pip-audit -s osv

# Verify Atlas repository boundary map
npx --yes @dogfood-lab/atlas@1.28.0 check
```

To run the local GPU dogfood suite (requires Florence-2 weights and a local GPU):

```bash
uv run --frozen pytest -m dogfood -v
```

## Fuzzing

`plain-sight` includes an [Atheris](https://github.com/google/atheris) fuzz harness in `fuzz/fuzz_plain_sight.py` covering CLI parsing, engine input validation, sidecar pairing/collision detection, atomic manifest/sidecar helpers, and MCP error/argument boundaries (strictly CPU-only; no model loading or network access).

- **Deterministic regression suite (all platforms):**
  ```bash
  uv run --frozen pytest -W error tests/test_fuzz_corpus.py -v
  ```
- **Continuous native fuzzing (Linux with `atheris` installed):**
  ```bash
  python fuzz/fuzz_plain_sight.py -max_total_time=60
  ```

## Pull Request Workflow

1. Branch from `main` with a focused change and clear commit messages.
2. Add or update tests under `tests/` (mark GPU-dependent tests with `@pytest.mark.dogfood`; keep all other tests CI-safe).
3. If you add or move top-level files or directories, update `atlas/boundaries.yaml` and regenerate the map with `npx --yes @dogfood-lab/atlas@1.28.0 map`.
4. Ensure `ruff check`, `pytest -W error -m "not dogfood"`, and `atlas check` all pass cleanly before opening a PR.
5. For security vulnerabilities, **do not** open a public issue or PR — follow [SECURITY.md](SECURITY.md).
