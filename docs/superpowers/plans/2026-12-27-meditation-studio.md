# Meditation Studio Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A public repo, `prokizzle/meditation-studio`, that is a Claude Code plugin: a local MCP server plus skills (including a guided `meditation-journey`) that turn a recording or script into a course in a plain catalog folder.

**Architecture:** The tested Python pipeline moves out of `becomingone` with its history and becomes the package `meditation_studio`. A thin provider seam hides ElevenLabs; a manifest module and a catalog module hold the frozen formats; deep operation functions combine steps; a FastMCP server exposes five tools, running long work as resumable jobs; skills drive the tools.

**Tech Stack:** Python 3.10+, uv (pyproject + `uv.lock`), `mcp` (official SDK, FastMCP, stdio), `elevenlabs>=2`, `silero-vad==6.2.3`, `torch>=2.13,<2.15`, ffmpeg/ffprobe, pytest.

**Spec:** `docs/superpowers/specs/2026-12-27-meditation-studio-design.md`

## Global Constraints

- License AGPL-3.0, copyright Nick Prokesch; the LICENSE text is the one in `prokizzle/goodparts` (sha256 starts `0d96a4ff68ad`).
- Commits under `Nick Prokesch <nick@prokes.ch>`. The local hook blocks commits on `main`: work on branch `build`, fast-forward `main` at the end. Never use `ALLOW_MAIN_COMMIT`.
- No material from the previous catalog's author and no old catalog names anywhere in the tree (history from `becomingone` is already clean of transcripts and defaults). Every author and voice is named by the operator.
- No secrets in the repo. `ELEVENLABS_API_KEY` comes from the environment.
- Nothing writes the catalog without an explicit `write=True` / `--write`; default is a dry run.
- Skills and docs never name third-party MCP servers.
- Keep `silero-vad` without extras; keep the `torch` cap and the reason comments from `requirements.in`.
- Every ElevenLabs call has a timeout (120 s per request).
- Nothing is pushed or created on GitHub without Nick's explicit yes (Task 10).

## Review Focus

1. A 30-minute recording: `process_recording` must return a job id at once, never block past an MCP client's wait. (Task 7 test `test_process_recording_returns_job_immediately`.)
2. `ELEVENLABS_API_KEY` unset or ffmpeg missing: the tool fails before starting a job, with a message saying what to set or install. (Task 3 `test_missing_key_message`, Task 6 `test_missing_ffmpeg_message`.)
3. Voicing stops halfway (crash or network error): rerunning skips chunks already on disk and finishes the rest. (Task 6 `test_voice_script_resumes`.)
4. `build_course` run twice with the same manifest: the second write changes nothing. (Task 4 `test_publish_is_idempotent`.)
5. A voice name the account doesn't have: a clear error naming the voice, before any audio is generated. (Task 3 `test_unknown_voice`.)

---

### Task 1: Create the repo from the pipeline's history

**Files:**
- Create: `~/repos/meditation-studio` (git repo), `LICENSE`, `README.md` (stub), `.gitignore`
- Move: `becomingone:tools/meditation-pipeline/*` → `pipeline/` (with history)
- Keep: `docs/superpowers/specs/…-design.md`, `docs/superpowers/plans/…` (already on disk; move aside first, restore after extraction)

- [ ] **Step 1:** Move `~/repos/meditation-studio/docs` to the scratchpad. Clone public `becomingone` (local copy at `/private/tmp/claude-501/s/773427866180/scratchpad/split/becomingone`) into `~/repos/meditation-studio` with `git clone --no-local`.
- [ ] **Step 2:** Run `git filter-repo --path tools/meditation-pipeline/ --path-rename tools/meditation-pipeline/:pipeline/ --path .github/workflows/meditation-pipeline-tests.yml --force`. Expect about 17 commits; `git log --format=%an%x09%ae | sort -u` shows only Nick.
- [ ] **Step 3:** `git switch -c build`. Restore `docs/`, add `LICENSE` (copy from `prokizzle/goodparts`), `.gitignore` (`.venv/`, `__pycache__/`, `output/`, `.meditation-studio/`), and a three-line `README.md` stub.
- [ ] **Step 4:** Verify the moved tests still run in place: `cd pipeline && python3 -m unittest -q`. Expected: OK (cross-repo checks skip).
- [ ] **Step 5:** Commit: `chore: start meditation-studio from becomingone's meditation pipeline`.

### Task 2: Package and lock

**Files:**
- Create: `pyproject.toml`, `uv.lock`, `src/meditation_studio/__init__.py`
- Move: `pipeline/{transcribe,vad,tts,static_catalog,publish}.py` → `src/meditation_studio/`; `pipeline/scripts/*.sh` → `src/meditation_studio/scripts/`; `pipeline/test_*.py` → `tests/`
- Delete: `pipeline/requirements.in`, `pipeline/requirements.txt` (their pins and comments move into `pyproject.toml`)

**Interfaces:**
- Produces: importable `meditation_studio.<module>`; console script `meditation-studio-mcp` (entry point `meditation_studio.server:main`, filled in Task 7).

- [ ] **Step 1:** Write `pyproject.toml`: `requires-python = ">=3.10"`, dependencies copied from `requirements.in` with their comments, plus `mcp>=1.2`; dev group `pytest`; hatchling build with `src/` layout; package data includes `scripts/*.sh`.
- [ ] **Step 2:** `git mv` the files; change test imports from `import publish` / `import static_catalog as sc` to `from meditation_studio import …`.
- [ ] **Step 3:** `uv lock && uv sync && uv run pytest -q`. Expected: the same tests pass as in Task 1 Step 4.
- [ ] **Step 4:** `uvx pip-audit` against `uv export --format requirements-txt`. Expected: no known vulnerabilities.
- [ ] **Step 5:** Commit: `build: package the pipeline as meditation_studio with uv`.

### Task 3: Provider seam for ElevenLabs

**Files:**
- Create: `src/meditation_studio/providers.py`, `tests/test_providers.py`
- Modify: `transcribe.py`, `tts.py` (keep their CLIs; call the seam)

**Interfaces:**
- Produces:
  - `class ProviderError(Exception)`
  - `transcribe(audio: Path, *, client=None) -> list[dict]` — segments `{"text", "startMs", "endMs"}` (reuse `build_segments`)
  - `synthesize(text: str, voice: str, out: Path, *, settings: dict | None = None, client=None) -> Path`
  - `elevenlabs_client() -> ElevenLabs` — raises `ProviderError` when `ELEVENLABS_API_KEY` is unset; 120 s request timeout.

- [ ] **Step 1: Failing tests**
```python
def test_missing_key_message(monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="ELEVENLABS_API_KEY"):
        elevenlabs_client()

def test_unknown_voice(tmp_path):
    fake = FakeClient(voices=["Aria"])
    with pytest.raises(ProviderError, match="No voice named 'Nobody'"):
        synthesize("Hello.", "Nobody", tmp_path / "a.mp3", client=fake)
    assert not (tmp_path / "a.mp3").exists()

def test_transcribe_returns_ms_segments(tmp_path): ...  # fake returns words in seconds; assert startMs/endMs ints
```
- [ ] **Step 2:** `uv run pytest tests/test_providers.py -q` → FAIL (module missing).
- [ ] **Step 3:** Implement `providers.py`; `FakeClient` lives in `tests/conftest.py`.
- [ ] **Step 4:** Tests pass; full suite passes.
- [ ] **Step 5:** Commit: `feat: put ElevenLabs behind transcribe and synthesize`.

### Task 4: Freeze the manifest and catalog formats

**Files:**
- Create: `src/meditation_studio/manifest.py` (the validation half of `publish.py`: `identifier`, `required_text`, `duration`, `choice`, `flag`, `chunk_tags`, `check_wrapping`, `inside`, `png_size`, `ends_on_grounding`, `session_duration`, `prepare`, `sessions`, `talk`), `src/meditation_studio/catalog.py` (from `static_catalog.py`), `docs/FORMATS.md`, `tests/test_formats.py`
- Delete (a deliberate change from the spec's "stays where it is": the catalog writer depends on `publish.prepare`, so the validation half moves here and the Supabase half goes): `publish.py` (its SQL/Supabase half — `sql_for`, `status_sql`, `request`, `pg_env`, `psql_env`, `run_sql`, `change_status`, `publish`, `main`) and in `catalog.py` the Supabase and live-site code (`supabase_*`, `published_supabase`, `import_supabase`, `compare_with_supabase`, `supabase_env`). History keeps them.

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class CatalogSettings: catalog_dir: Path; id_prefix: str; base_url: str | None = None`
  - `catalog.publish_manifest(settings: CatalogSettings, manifest_path: Path, reviewed_by: str, write: bool) -> dict` (report: added/changed/removed ids, files written)
  - `catalog.unpublish(settings: CatalogSettings, ids: list[str], write: bool) -> dict`
  - `catalog.check(settings: CatalogSettings) -> list[str]` (problems; needs `base_url`)
  - `manifest.prepare(manifest: dict, directory: Path, id_prefix: str) -> tuple[list[dict], list[dict]]`
  - `SCHEMA = 1` stays; `catalog.json` gains no new required fields.

- [ ] **Step 1: Failing tests**
```python
def test_no_old_catalog_names_in_package():
    src = "".join(p.read_text() for p in Path("src").rglob("*.py"))
    assert FORBIDDEN not in src.lower()  # the old catalog name, built from parts

def test_id_prefix_is_enforced(tmp_path):  # manifest id "other-x" with id_prefix "demo-" → ValueError naming the id
def test_publish_is_idempotent(tmp_path):  # write twice; second report has no added/changed/removed and catalog.json bytes equal
def test_dry_run_writes_nothing(tmp_path): # write=False leaves catalog_dir empty
```
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Split and rename: replace the hard-coded `CATALOG` name, the bucket constant, `DEFAULT_SITE_DIR`, `DEFAULT_BASE_URL`, `tenant_of` and the old `storage://` content URL with `CatalogSettings` fields; the CLI (`python -m meditation_studio.catalog publish|unpublish|check`) takes `--catalog-dir`, `--id-prefix`, `--base-url`, `--write`. Port the existing catalog and manifest tests to the new names; drop tests of deleted code.
- [ ] **Step 4:** Write `docs/FORMATS.md`: the manifest fields (from the README section "Manifest and publishing", prefix generalized) and `catalog.json` schema 1, marked frozen. Tests pass.
- [ ] **Step 5:** Commit: `feat!: generic manifest and catalog formats, frozen at schema 1`.

### Task 5: Jobs

**Files:**
- Create: `src/meditation_studio/jobs.py`, `tests/test_jobs.py`

**Interfaces:**
- Produces:
  - `class JobStore(root: Path)` — default root `./.meditation-studio/jobs`
  - `JobStore.start(kind: str, fn: Callable[[Callable[[float, str], None]], dict]) -> str` (runs `fn(progress)` on a thread; returns job id)
  - `JobStore.status(job_id: str) -> dict` — `{"id","kind","state": "running"|"done"|"failed","progress": float,"message": str,"result": dict|None,"error": str|None}`; persisted as `<root>/<id>.json` after every update.

- [ ] **Step 1: Failing tests** — `test_job_reports_progress_then_result`, `test_failed_job_keeps_error`, `test_unknown_job_id` (raises `KeyError` with the id), `test_status_survives_new_store` (new `JobStore(root)` reads a finished job from disk).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Pass.
- [ ] **Step 5:** Commit: `feat: background jobs with persisted status`.

### Task 6: Operations

**Files:**
- Create: `src/meditation_studio/ops.py`, `tests/test_ops.py`

**Interfaces:**
- Consumes: `providers.transcribe/synthesize`, `vad.build_segment_map`/`decode_audio`, `scripts/audio-split.sh`, `audio-normalize.sh`, `manifest.prepare`, `catalog.publish_manifest`.
- Produces:
  - `process_recording(audio: Path, out_dir: Path, *, skip_vad=False, progress=noop) -> dict` — writes `transcript.json`, `vad.json`; returns `{"sections": [...draft {name, startMs, endMs, transcript}], "durationMs": int}`; draft section boundaries fall in the longest silences between transcript segments.
  - `voice_script(sections: list[dict], voice: str, out_dir: Path, *, settings=None, progress=noop) -> dict` — one mp3 per section, named `<sha256 of voice+text>.mp3`; existing files are skipped.
  - `edit_audio(audio: Path, segments: list[dict], out_dir: Path, *, normalize=True) -> list[Path]`
  - `build_course(manifest_path: Path, settings: CatalogSettings, reviewed_by: str, write=False) -> dict`
  - `require_ffmpeg() -> None` — raises `RuntimeError("ffmpeg and ffprobe must be on PATH: install them with your package manager")`.

- [ ] **Step 1: Failing tests**
```python
def test_voice_script_resumes(tmp_path):
    fake = FakeClient(voices=["Aria"], fail_on_call=2)
    with pytest.raises(ProviderError): voice_script(SECTIONS_3, "Aria", tmp_path, client=fake)
    assert len(list(tmp_path.glob("*.mp3"))) == 1
    fake2 = FakeClient(voices=["Aria"]); voice_script(SECTIONS_3, "Aria", tmp_path, client=fake2)
    assert fake2.calls == 2 and len(list(tmp_path.glob("*.mp3"))) == 3

def test_missing_ffmpeg_message(monkeypatch): # PATH without ffmpeg → RuntimeError mentioning "ffmpeg and ffprobe"
def test_process_recording_drafts_sections(tmp_path): # fake transcript + silence map → sections split at the two longest gaps
def test_edit_audio_rejects_out_of_range(tmp_path)    # needs ffmpeg; skip if absent
```
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement (`ops` functions take an optional `client` passed through to providers, for tests). **Step 4:** Pass.
- [ ] **Step 5:** Commit: `feat: process, voice, edit and build operations`.

### Task 7: MCP server

**Files:**
- Create: `src/meditation_studio/server.py`, `tests/test_server.py`

**Interfaces:**
- Consumes: `ops.*`, `JobStore`, `CatalogSettings`.
- Produces: FastMCP server named `meditation-studio`, tools:
  - `process_recording(audio_path: str, out_dir: str, skip_vad: bool = False) -> {"job_id": str}`
  - `voice_script(sections_path: str, voice: str, out_dir: str) -> {"job_id": str}`
  - `edit_audio(audio_path: str, segments: list[dict], out_dir: str, normalize: bool = True) -> {"files": list[str]}`
  - `build_course(manifest_path: str, catalog_dir: str, id_prefix: str, reviewed_by: str, write: bool = False) -> dict`
  - `job_status(job_id: str) -> dict` (Task 5 shape)
  - `main()` runs stdio.
- Preconditions checked before a job starts: input file exists, `require_ffmpeg()`, and for `voice_script` `elevenlabs_client()`; failures return a tool error with the message.

- [ ] **Step 1: Failing tests** with `mcp.shared.memory.create_connected_server_and_client_session`: `test_lists_five_tools`, `test_process_recording_returns_job_immediately` (patched op sleeps 2 s; call returns in < 0.5 s with a job id; `job_status` later shows `done`), `test_missing_input_file_is_tool_error`, `test_build_course_defaults_to_dry_run`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Pass; `uv run meditation-studio-mcp` starts and waits on stdin (Ctrl-C to stop).
- [ ] **Step 5:** Commit: `feat: MCP server with five tools`.

### Task 8: Plugin and skills

**Files:**
- Create: `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `skills/process-recording/SKILL.md`, `skills/build-course/SKILL.md`, `skills/write-script/SKILL.md`, `skills/meditation-journey/SKILL.md`, `scripts/check-skills.py`, `tests/test_skills.py`

**Interfaces:**
- `plugin.json`: name `meditation-studio`, version `0.1.0`, license `AGPL-3.0-only`, `mcpServers.meditation-studio = {"command": "uv", "args": ["run", "--project", "${CLAUDE_PLUGIN_ROOT}", "meditation-studio-mcp"]}`.
- `marketplace.json`: marketplace `meditation-studio` listing the one plugin with `source: "./"`.

- [ ] **Step 1: Failing tests** — `scripts/check-skills.py` (run by `test_skills.py`) fails when: a SKILL.md lacks `name`/`description` frontmatter or `name` ≠ folder; any file in `skills/` mentions the old catalog name, its author's first name, or a third-party MCP server name from the list in `claude-code-plugins/scripts/check-skills.mjs`; a skill names a tool the server doesn't define.
- [ ] **Step 2:** Run → FAIL (no skills).
- [ ] **Step 3:** Write the skills:
  - `process-recording`: start `process_recording`, poll `job_status`, present draft sections for review, then `edit_audio`; writes a manifest per `docs/FORMATS.md`.
  - `build-course`: order meditations, titles, metadata, author (always asked, never assumed); `build_course` dry run first, `write: true` only after the user says yes.
  - `write-script`: write a script for a listener and length; pacing notes kept out of TTS text; then `voice_script` with a voice the user names.
  - `meditation-journey`: the 8 phases in the spec table; tracker `docs/MEDITATION-JOURNEY-PLAN.md` with statuses `pending | in-progress | done | skipped: reason`; asks before every decision; Phase 6 (review) can never be skipped; a direct question gets a direct answer instead of the journey; ends with "Inspired by the guided journeys in wondelai/skills" and a link.
- [ ] **Step 4:** `uv run pytest -q` passes. In Claude Code: `claude plugin marketplace add ~/repos/meditation-studio && claude plugin install meditation-studio@meditation-studio` and confirm the five tools appear (`claude mcp list` shows it connected).
- [ ] **Step 5:** Commit: `feat: Claude Code plugin with four skills including meditation-journey`.

### Task 9: README and CI

**Files:**
- Modify: `README.md`; replace `.github/workflows/meditation-pipeline-tests.yml` with `.github/workflows/ci.yml`

- [ ] **Step 1:** `ci.yml`: ubuntu-latest, `astral-sh/setup-uv` pinned by SHA, `apt-get install ffmpeg`, `uv sync --locked`, `uv run pytest -q`, `uv run python scripts/check-skills.py`, `actionlint`. No secrets; ElevenLabs tests use fakes.
- [ ] **Step 2:** README: what it is (one paragraph), install (plugin, or skills folder for other agents), setup (uv, ffmpeg, `ELEVENLABS_API_KEY`), the five tools, the journey, formats link, license, credit line for wondelai/skills journeys.
- [ ] **Step 3:** Run CI locally: `uv sync --locked && uv run pytest -q && actionlint`. Expected: all pass.
- [ ] **Step 4:** Scan: `gitleaks git . --redact` → no findings; a case-insensitive `git grep` for the old catalog name → nothing. (Older commits from `becomingone` still mention the SAT catalog; that history is already public there.)
- [ ] **Step 5:** Commit `docs: README and CI`; `git switch main && git merge --ff-only build`.

### Task 10: Hand-off (needs Nick's yes)

- [ ] **Step 1:** In `becomingone` (`~/repos/...` clone of the public repo), on a branch: delete `tools/meditation-pipeline/` and `.github/workflows/meditation-pipeline-tests.yml`, add a README line pointing to `prokizzle/meditation-studio`; run its tests. Bump the old catalog app's `vendor/becomingone` pin only if its tests still pass.
- [ ] **Step 2:** Ask Nick before: creating public `prokizzle/meditation-studio` and pushing `main`; opening the `becomingone` PR; archiving `prokizzle/awareness-studio`.
