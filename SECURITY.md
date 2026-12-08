# Security

## Supported Versions

| Version | Supported |
|---------|-----------|
| 1.1.x   | Yes       |
| < 1.1   | No        |

## Reporting a Vulnerability

Please report security vulnerabilities privately via GitHub Security Advisories:

- **Private Advisory (preferred):** https://github.com/mcp-tool-shop-org/plain-sight/security/advisories/new
- **Email:** **64996768+mcp-tool-shop@users.noreply.github.com**

Do **not** open public GitHub issues for suspected security vulnerabilities.

Include: description, steps to reproduce, version affected, and potential impact.

### Response timeline

| Action | Target |
|--------|--------|
| Acknowledge report | 48 hours |
| Assess severity | 7 days |
| Release fix | 30 days |

## Threat model

plain-sight operates **locally only**.

- **Data touched:** local image files (read-only); HuggingFace model cache
  (downloaded once); `.txt` caption sidecars (the ONLY files it writes, at
  caller-specified locations), plus one optional JSON manifest if explicitly
  requested.
- **No network egress at runtime** — the model downloads once on first use,
  then all inference is local.
- **No remote code execution** — the engine uses transformers' native
  Florence-2 classes only; `trust_remote_code` is never passed, so no
  hub-fetched Python ever executes.
- **No secrets handling** — does not read, store, or transmit credentials or
  API keys.
- **No telemetry** — nothing is collected or sent.
- **Bounded writes** — the only mutation is writing caption sidecars where
  the caller asked (`out_dir` or next to the image); images are opened
  read-only and never modified; existing sidecars are only replaced when
  `overwrite` is explicitly set.
- **Structured errors only** — raw stack traces are never exposed to MCP
  clients or CLI users (set `PLAIN_SIGHT_LOG_LEVEL=DEBUG` server-side for
  tracebacks).
