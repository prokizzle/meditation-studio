# Task 9 report: README and CI

Base: ad0c9cf9442eb5c698329ba736aec62784587c7d (branch build).

## Done
- Replaced .github/workflows/meditation-pipeline-tests.yml with .github/workflows/ci.yml: ubuntu-latest, checkout (existing pinned SHA), astral-sh/setup-uv pinned to 36300bab3f61b84e19f32b6bd26b7897f3c7e951 (v10.4.2, looked up via gh api), apt ffmpeg, uv sync --locked, uv run pytest -q, scripts/check-skills.py, actionlint v1.7.7 via its download script. No secrets.
- Rewrote README.md: description, install (plugin / skills folder), setup (uv, ffmpeg, ELEVENLABS_API_KEY), five tools, skills/journey, formats link, development, license, wondelai/skills credit.

## Verification
- actionlint .github/workflows/ci.yml: clean (actionlint installed locally).
- uv sync --locked && uv run pytest -q: 127 passed, 35 subtests passed.
- uv run python scripts/check-skills.py: ok: skills valid.
- gitleaks git . --redact: no leaks found (30 commits).
- Step 5 merge skipped per controller ruling; commit on build only.

## Concerns
- `git grep -il example` is NOT empty: pipeline/README.md (many hits), plus plan and spec docs under docs/superpowers (they state the rule). pipeline/README.md is a leftover of the old SAT pipeline and violates the no-example constraint; needs removal or rewrite (outside this task).
- The CI actionlint step downloads from raw.githubusercontent.com by tag, not SHA-pinned.
- uv sync --locked on Linux may pull large torch wheels; CI time/disk not verified.

## Fix round 1

Finding 1 (pipeline/README.md violated the no-example rule): removed `pipeline/` entirely
(`git rm -r pipeline`; it held only a stale README and .gitignore; nothing in src, tests, scripts,
skills or pyproject references it).

Covering check: `git grep -il example` now lists only
`docs/superpowers/plans/2026-12-27-meditation-studio.md` and
`docs/superpowers/specs/2026-12-27-meditation-studio-design.md` (they state the rule; acceptable).

Command: `uv run pytest -q`
Output: `Pytest: 127 passed in 7.59s`
