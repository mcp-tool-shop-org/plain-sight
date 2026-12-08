# plain-sight: how it works

Mapped at 2026-12-08 from commit 134dee7 by Atlas 1.28.0.

## What this is

6 parts, mostly Python (12 files), CSS (2), TypeScript (2), Astro (1), JavaScript (1) and shell (1). Work enters through 5 doors; the busiest is CI, which reaches 3 parts. It deploys a site to GitHub Pages. People run plain-sight and plain-sight-mcp.

## What changed since 2026-12-05 (5461db4)

- fuzz now imports src.
- tests now imports fuzz.
- CI's pull request trigger now also names `main` and no longer names `.github/workflows/**`, `atlas/**`, `codecov.yml`, `pyproject.toml`, `site/astro.config.mjs`, `site/package-lock.json`, `site/package.json`, `src/**` and `tests/**`.
- CI's push trigger now also names `fuzz/**`, `main` and `uv.lock`.
- CI now also checks fuzz/ and src/.
- And 1 more change to a door.
- fuzz is a new part, drawn from `fuzz/**`.
- 7 files added and 11 changed content, across 5 parts.

## What comes in

1. **CI.** On a pull request to main; on a push to main touching 11 paths; or by hand. Runs src/plain_sight/engine.py, src/plain_sight/server.py and tests/; checks fuzz/ and src/.
2. **Deploy site to GitHub Pages.** On a push to main touching 2 paths; or by hand. Runs site/astro.config.mjs and site/src/.
3. **OpenSSF Scorecard.** On a `branch_protection_rule` event; on a schedule (`41 12 * * 5`), Friday at 12:41 UTC; or by hand. Runs no file this map can see.
4. **plain-sight** (a command people run). Runs src/plain_sight/cli.py.
5. **plain-sight-mcp** (a command people run). Runs src/plain_sight/server.py.

## What happens through CI

1. The workflow runs src/plain_sight/engine.py and src/plain_sight/server.py in src and tests/ in tests; it checks fuzz/ in fuzz and src/ in src.
2. It uploads coverage to Codecov.

## Who reads the results

CI writes nothing this map can see.

## The other doors

**Deploy site to GitHub Pages** runs site/astro.config.mjs and site/src/, and deploys the site.

**OpenSSF Scorecard** runs no file this map can see and uploads a SARIF report to code scanning.

**plain-sight** (a command people run) runs src/plain_sight/cli.py.

**plain-sight-mcp** (a command people run) runs src/plain_sight/server.py.

## What breaks what

- **src** is imported by 1 part (fuzz), and by 1 more only from tests; it sits on the path of 3 doors.
- **fuzz** is imported only from tests, by 1 part (tests), and sits on the path of 1 door.

## What tends to change together

No two source files changed together often enough to name.

Window: 180 days; a pair counts from 3 shared commits, since 0 source files reach 10 revisions; the floor rises to 10 when 25 do.

## What no test touches

Every code part is imported by at least one test.

verify.sh runs in no workflow.

## Written but never read

No place this map can see is written, so none goes unread.

## Helpers that look duplicated

No two parts export a helper that looks alike.

## Generated, never hand-edited

Nothing in this repository writes to a tracked place this map can see.

## Hand-authored

People write .github/, the repository root and site/; 1 write with a path built at run time may land here.

## Where to start

.github/workflows/ci.yml → src/plain_sight/server.py → src/plain_sight/engine.py

Read those in order to follow one pull request end to end.

## What this map cannot see

- 1 write and 4 reads use paths built at run time and are not named here.
- 2 writes and 2 reads go to a path their caller passes, not to this repository.
- Statistics confidence is low: fewer than 25 source files reach 10 revisions in the window.

Regenerate with `npx --yes @dogfood-lab/atlas map`.
