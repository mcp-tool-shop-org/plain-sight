# plain-sight: how it works

Mapped at 2027-01-02 from commit 9b7ee88 by Atlas 1.28.0.

## What this is

6 parts, mostly Python (14 files), Astro (3), TypeScript (3), CSS (2), JavaScript (1) and shell (1). Work enters through 5 doors; the busiest is CI, which reaches 4 parts. It deploys a site to GitHub Pages. People run plain-sight and plain-sight-mcp.

## What changed since 2026-12-08 (134dee7)

- CI's push trigger now also names `site/**` and no longer names `site/astro.config.mjs`, `site/package-lock.json` and `site/package.json`.
- CI now also runs site/astro.config.mjs and site/src/.
- CI now also checks src/plain_sight/.
- .github/workflows/ci.yml is now read by .github/workflows/ci.yml and tests/test_wave_g7_plain_sight.py.
- .github/workflows/pages.yml is now read by .github/workflows/ci.yml and tests/test_wave_g7_plain_sight.py.
- codecov.yml is now read by tests/test_wave_g7_plain_sight.py.
- And 8 more new writers and readers of places.
- 5 files added and 17 changed content, across 5 parts.

## What comes in

1. **CI.** On a pull request to main; on a push to main touching 9 paths; or by hand. Runs src/plain_sight/engine.py, src/plain_sight/server.py, tests/ and 4 more; checks fuzz/ and src/.
2. **Deploy site to GitHub Pages.** On a push to main touching 2 paths; or by hand. Runs site/astro.config.mjs and site/src/.
3. **OpenSSF Scorecard.** On a `branch_protection_rule` event; on a schedule (`41 12 * * 5`), Friday at 12:41 UTC; or by hand. Runs no file this map can see.
4. **plain-sight** (a command people run). Runs src/plain_sight/cli.py.
5. **plain-sight-mcp** (a command people run). Runs src/plain_sight/server.py.

## What happens through CI

1. The workflow runs site/astro.config.mjs and site/src/ in the site, src/plain_sight/engine.py and src/plain_sight/server.py in src, and tests/ in tests; it checks fuzz/ in fuzz and src/ in src.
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
- **the site** is imported by no other part and sits on the path of 2 doors.
- **fuzz** is imported only from tests, by 1 part (tests), and sits on the path of 1 door.

## What tends to change together

- **src/plain_sight/cli.py** and **src/plain_sight/engine.py** changed together in 4 of 8 commits, inside the src part.

Confidence is low: fewer than 25 source files reach 10 revisions in the window.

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
- 2 reads go to a path their caller passes, not to this repository.
- 1 write goes to the directory the command is run in or a path its caller passes, not to this repository.
- Statistics confidence is low: fewer than 25 source files reach 10 revisions in the window.

Regenerate with `npx --yes @dogfood-lab/atlas map`.
