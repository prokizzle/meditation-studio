# Meditation content pipeline

Tools that turn recordings or scripts into catalog content for the meditation apps: transcription
(`transcribe.py`), voice activity detection (`vad.py`), text to speech (`tts.py`), audio helpers
(`scripts/*.sh`), the Supabase publisher (`publish.py`) and the static catalog writer
(`static_catalog.py`). The catalog they write is the Example Awareness Training one (`example_`
tables, `example-` ids, the `example-content` bucket and Hosting site); the app that reads it lives in
a separate, private repository.

Migrated from an earlier standalone pipeline on 2026-09-13, whose Firebase publisher was replaced
with a Supabase publisher. No source transcripts, style guide or voice is included: every author
and voice is named by the operator (see "Manifest and publishing" and `tts.py --voice`).

## Setup

Run from this repository's root. Python dependencies stay inside this tool;
there is no app dependency or lockfile change. Install ffmpeg (includes ffprobe)
and PostgreSQL's `psql` client through your usual system package manager.

The install needs Python 3.10 or newer and, on a Mac, macOS 14 or newer on Apple silicon: the
locked torch (2.14) publishes no wheel for Python 3.9, for macOS 13 or for Intel Macs, so the
install stops there rather than fall back to an older torch with known advisories. macOS's own
`/usr/bin/python3` is 3.9; use a newer interpreter (mise, Homebrew or uv).

```sh
python3 --version   # 3.10 or newer
python3 -m venv tools/meditation-pipeline/.venv
tools/meditation-pipeline/.venv/bin/pip install --require-hashes -r tools/meditation-pipeline/requirements.txt
```

`requirements.txt` is a lock: every package, direct or not, pinned to one version with its
hashes, so every operator machine gets the same, audited set (GOO-805). `--require-hashes`
refuses any file that does not match. Do not edit the lock by hand; change `requirements.in`,
which lists the direct dependencies, and regenerate:

```sh
uv pip compile tools/meditation-pipeline/requirements.in --universal --python-version 3.10 \
  --generate-hashes -o tools/meditation-pipeline/requirements.txt
uvx pip-audit -r tools/meditation-pipeline/requirements.txt
```

`--universal` keeps one lock for macOS and Linux: its Linux-only entries (the NVIDIA CUDA
packages torch pulls on Linux) carry markers, so a Mac skips them. Re-run the checks below from
a fresh venv before committing a new lock.

Provide `ELEVENLABS_API_KEY` in the environment for transcription/TTS. For publishing,
provide `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and `DATABASE_URL` for the **same**
Supabase project. Do not copy credentials from the old repository.
`DATABASE_URL` needs catalog write privileges; `publish.py` parses it into the discrete
libpq `PGHOST`/`PGPORT`/`PGUSER`/`PGPASSWORD`/`PGDATABASE` environment variables (and
`PGSSLMODE`, if the URL sets `sslmode`) that `psql` actually reads, never passing the raw
URI through `PGDATABASE` or as a command-line argument. The URL must include a database
name; publishing fails fast if it does not. Keep credentials out of manifests and source
control.

## Workflows

The agent skills below drove these tools in the monorepo; they are not part of this repository.

- `process-meditation`: recording → timestamped transcription → reviewed sections → normalized audio.
- `generate-course`: outline → scripts in the teacher's style → ElevenLabs audio → ordered course.
- `generate-templates`: reusable intros, techniques, practice, rescues and closings.

`tts.py --voice "<voice name>" --sections sections.json -o output/chunks/` accepts
an array of `{ "name": "Settling", "text": "All right..." }`. The default model is
`eleven_multilingual_v2`; `--stability`, `--similarity`, and `--style` configure delivery.
`--voice` is required and has no default: it names a voice in the connected ElevenLabs
account, resolved by name, not a hardcoded ID.
Bracketed pacing notes belong in review copy, never in TTS input. Store desired pauses
in the manifest; the current catalog does not automatically apply those notes.

`transcribe.py recording.mp3 -o transcript.json` uses Scribe v2. Outputs and VAD
boundaries use milliseconds. [ElevenLabs word timestamps](https://elevenlabs.io/docs/api-reference/speech-to-text/convert)
arrive in seconds and are converted before grouping. `vad.py recording.mp3 -o vad.json`
is optional. It decodes, downmixes and resamples the recording to 16 kHz mono with the
system `ffmpeg`, then runs Silero VAD from the `silero-vad` PyPI package pinned in
`requirements.in` and locked in `requirements.txt`. Nothing is downloaded from GitHub at run time, and neither `torchaudio`
nor TorchCodec is used, so no `DYLD_*` library path is needed. Keep `silero-vad` installed
**without extras**: `silero-vad[audio]` and `silero-vad[all]` pull `torchaudio<2.10` and
`torchcodec` back in. PyTorch may print two harmless warnings on stderr: "Failed to
initialize NumPy", since NumPy is not a dependency, and a `FutureWarning` that
`torch.jit.load` is deprecated, which is how `silero-vad` 6.2.3 loads its model. That
deprecation is why `requirements.in` caps `torch` below 2.15. If `ffmpeg` is missing, `vad.py` exits with an install hint;
the process-meditation skill's `--skip-vad` skips this step.

## Manifest and publishing

Use `output/<content-name>/manifest.json` as the editable source of truth. Audio paths
are relative to the manifest. Keep IDs stable for updates; all IDs use the `example-`
prefix to avoid collisions with the existing catalog. A course manifest contains its
**complete ordered list** of meditations, not an append operation.

Every meditation and talk needs an author. Set `author` at the top level of the manifest for the
whole bundle, or on a meditation or talk to override it; the publisher refuses a meditation or
talk with neither, so no name is ever filled in for you.

```json
{
  "course": {"id": "example-foundations", "title": "Awareness Foundations", "description": "A progressive practice."},
  "author": "<teacher name>",
  "meditations": [{
    "id": "example-foundations-day-1",
    "metadata": {
      "suggestedTitle": "Day 1: Noticing",
      "description": "Begin with body awareness.",
      "themes": ["awareness", "grounding"],
      "difficulty": "beginner",
      "reflectionPrompts": ["What did you notice?"]
    },
    "sections": [{
      "id": "example-foundations-day-1-intro",
      "name": "Settling",
      "function": "intro",
      "transcript": "All right, let's go ahead and settle in.",
      "audio": "day-1/001.mp3",
      "startMs": 0,
      "endMs": 42000,
      "isRescue": false
    }]
  }],
  "templates": []
}
```

For standalone recordings omit `course`. For templates omit `course` and `meditations`,
and put sections directly in `templates`. Template categories map to `intro`, `body`,
`rescue`, `closing`; retain finer categories in the manifest. `isRescue: true` maps to
`function: rescue`. Templates have a null `meditation_id`.

**Chunk tags (SAT-124).** Each section may carry Studio's tags (SAT-123); each maps to a
`example_chunks` column and is checked before any upload, as the database checks it:

| Section field | Column | Values (default) |
|---|---|---|
| `source` | `source` | `recorded` or `ai_voice` (its meditation's `source`, else the manifest-level `source`, else `recorded`) |
| `phase` | `phase` | a lower-case word (none) |
| `themes` | `themes` | list of lower-case words, such as `self_compassion` (`[]`) |
| `depth` | `depth` | `standard` or `deeper` (`standard`) |
| `wrapGroup`, `wrapRole` | `wrap_group`, `wrap_role` | a group name, and `check_in`, `permission`, `deeper` or `grounding` (none) |
| `stretchable` | `stretchable` | `true`/`false` (`false`) |
| `courseOnly` | `course_only` | `true`/`false` (`false`): refers to other material, never in a daily mix |
| `healthFlag` | `health_flag` | `claim` or `topic` (none), App Compliance's health flag |

A `deeper` section names its `wrapGroup` with `wrapRole: "deeper"` and must have a `check_in` and a
`permission` section of that group before it and a `grounding` one after it, in the same
meditation; a template cannot be deeper. A meditation may set its own `source` (stored on
`example_meditations.source`), which overrides the manifest's; its sections must all be of that
source. A course cannot mix recorded and AI-voiced audio, in its meditations or their chunks. The
manifest-level `tenant` (default `example`) is the teacher's app key: rows are readable only in
that app.

**Course sessions, talks and cover art (SAT-130).** A course can be a list of sessions instead of
a flat list of meditations. Each session plays an optional **talk** whole and then one of the
manifest's meditations, and carries its own notice. Put the sessions at the top level of the
manifest, beside `course` and `meditations`:

```json
{
  "course": {"id": "example-foundations", "title": "Foundations of Awareness",
             "description": "Eight sessions and a bonus.", "cover": "art/course.png"},
  "meditations": [{
    "id": "example-foundations-meditation-1",
    "metadata": {"suggestedTitle": "Meditation 1"},
    "sections": [
      {"id": "example-foundations-meditation-1-01", "function": "intro", "audio": "audio/m1-01.mp3",
       "transcript": "..."},
      {"id": "example-foundations-meditation-1-02", "function": "closing", "audio": "audio/m1-02.mp3",
       "transcript": "...", "groundingEnd": true}
    ]
  }],
  "sessions": [{
    "order": 1,
    "id": "example-foundations-session-1",
    "title": "Session 1",
    "description": "What this session is about.",
    "talk": {"id": "example-foundations-talk-1", "title": "Talk 1", "audio": "audio/talk-1.mp3",
             "cover": "art/talk-1.png"},
    "meditationId": "example-foundations-meditation-1",
    "notice": "The notice App Compliance approved: not therapy; 988; SAMHSA 1-800-662-4357.",
    "cover": "art/session-1.png"
  }]
}
```

- `order` runs 1, 2, 3 ... with no gaps or repeats; sessions play in that order, whatever their
  position in the list. `id`, `title`, `meditationId` and `notice` are required; `description`
  (default empty), `talk` and `cover` are optional. A bonus session is one with no `talk`.
- `meditationId` names a meditation of the **same** manifest, each meditation is in exactly one
  session, and every meditation of a sessioned manifest is in a session. Each session's meditation
  must end on a grounding chunk: its last section carries `"groundingEnd": true` or
  `"wrapRole": "grounding"` (with its `wrapGroup`).
- A `talk` is one MP3 played whole, never split into sections. It becomes a `example_talks` row
  (not a `example_meditations` row) whose `audio_url` names the uploaded file in the private
  `example-content` bucket. Shipped app builds list every meditation they can read as a standalone
  meditation, so a talk kept among the meditations would show up and play on its own, without its
  session or notice; in its own table, old builds never see it. Its `source` defaults like a
  meditation's, and a course still cannot mix recorded and AI-voiced audio, talks included.
- The course's `meditation_ids` lists the sessions' meditations in session order, so app builds
  that only read `meditation_ids` play every meditation as a lesson of a flat course. Rows go to
  `example_course_sessions` and `example_talks`, which `--promote` and `--unpublish` carry with their
  course. Name the **course**: a session id is refused (`example_session_id`), since a session moves
  only with its course. A republished course replaces its session list: a session no longer listed
  is deleted, and a course republished without `sessions` has none.
- `cover` (course, session, talk or meditation) is a 1024x1024 PNG inside the manifest's
  directory. It is uploaded, hash-addressed, to `example-content` and stored as
  `storage://example-content/example/<sha256>.png` in `cover_asset`. The app can read it only where
  it can read the row that names it. A republish never clears a cover: a row whose manifest names
  no `cover` keeps the one it has (change or remove a cover by naming a new one, or in SQL).
- **Promotion gate.** Shipped builds (before the SAT-135 client) do not show sessions, talks or
  the session notice: they play a sessioned course's meditations as a flat course. Publish it as
  drafts freely (only listed reviewers hear drafts), but do not `--promote` a sessioned course
  until the SAT-135 client is the minimum supported Example build, or App Compliance has accepted
  the flat, notice-less presentation for older builds.

```sh
# Validates every file and measures actual MP3 durations; no network or credentials needed.
python3 tools/meditation-pipeline/publish.py "tools/meditation-pipeline/output/<content-name>/manifest.json" --url https://PROJECT.supabase.co

# After reviewing the exact target and content, write the same manifest as drafts:
python3 tools/meditation-pipeline/publish.py "tools/meditation-pipeline/output/<content-name>/manifest.json" --live

# After the reviewers have heard the drafts in the app, publish them (a course brings its
# meditations and its sessions, a session its talk, a meditation its sections), or take published
# content back to draft:
python3 tools/meditation-pipeline/publish.py --promote example-<course-id> --reviewed-by "<who reviewed>" --live
python3 tools/meditation-pipeline/publish.py --unpublish example-<course-id> --live
```

The dry run prints the exact catalog rows. The live run uploads hash-addressed MP3s and PNG covers to the
private `example-content` bucket and atomically upserts, in this order, `example_meditations`,
`example_talks`, `example_chunks`, `example_courses` and `example_course_sessions` using `psql`
(`WRITE_ORDER` in `publish.py`). A catalog id names one row across those five tables: the
migration's id guard refuses an id another table holds, and promote and unpublish move each
table's rows by that table's own ids. Re-running
with stable IDs updates the same content and removes obsolete sections only for included
meditations. Removing a meditation from a course removes its membership, not its catalog
entry. Templates absent from a later manifest are not deleted. Failed database writes
roll back together; uploaded files may remain unreferenced and can be reused on retry.

**Draft stage (SAT-126):** `--live` writes every row as a `draft`. Drafts are readable only by
accounts listed in `example_content_reviewers` (service-role only), who hear them in the Example
app as they will ship; other listeners read `published` rows only. `--promote ... --reviewed-by`
publishes, recording who reviewed; `--unpublish` returns content to draft. The database refuses,
at commit, a published course with a draft meditation and a published meditation with a draft
section, so promote a course, not its parts. `--live` refuses to rewrite content that is already
published unless `--replace-published` is given, which takes it back to draft. Without Postgres
error output, look for `example_live_content`, `example_publish_order` or `example_unknown_id`.

**Private audio (SAT-126 PR 2):** `example-content` is a private bucket created by the migration
`*_example_private_audio.sql`, with the read policy that lets a signed-in reader sign an object
only when a catalog row they can read names it; drafts' audio therefore reaches reviewers only.
Rows store `storage://example-content/example/<sha256>.mp3`, never a public URL, and the app signs
each object for six hours. The publisher refuses a missing or public bucket and never creates
one. A URL signed before an unpublish keeps working until it expires.

**Catalog limits:** the tables have no product-specific visibility beyond the `example_` prefix.
Meditation descriptions, difficulty, reflection prompts, per-section tags, names, template
categories, and pacing/trim/split decisions remain in the local manifest because the
current tables have no columns for them. Durations are measured and rounded to integer
seconds to match the existing schema; spoken duration is not the intended session length.
Do not claim those editorial fields or silence scheduling are available in the app.

## Static catalog (goodparts-dfkb)

Example Awareness Training reads its catalog from static files on Firebase Hosting, not from
Supabase: one `catalog.json` plus the audio and covers under content-hash paths, on the Hosting
site `example-content` of the Firebase project `goodparts-prod`
(`https://example-content.web.app/catalog.json`). `static_catalog.py` writes that site's directory,
`firebase/hosting/example-content/` in the private example-awareness repository: set
`EXAMPLE_AWARENESS_DIR` to that checkout, or keep it beside this repository, or pass `--site-dir`. `catalog.json` is
committed there; `audio/` and `covers/` are gitignored, re-fetched by hash before a deploy
(`sync`), and kept in an archive outside the repository.

```sh
# Write a reviewed manifest into the site directory (dry run without --write). A course brings its
# meditations, sessions and talks; chunks, sessions and talks the manifest no longer names are
# dropped; a row keeps its cover and a course its first published_at when the manifest names none.
python3 tools/meditation-pipeline/static_catalog.py publish "tools/meditation-pipeline/output/<content-name>/manifest.json" --reviewed-by "<who reviewed>" --write

# Take content out of the catalog: a course with its sessions, its meditations unless another
# course holds them, their chunks, and talks no session names any more. Session ids are refused.
python3 tools/meditation-pipeline/static_catalog.py unpublish example-<course-id> --write

# Re-download every audio and cover file catalog.json names and the directory lacks, from the live site.
python3 tools/meditation-pipeline/static_catalog.py sync

# Check the live site: catalog.json parses, every named file answers and matches its sha256 name.
python3 tools/meditation-pipeline/static_catalog.py check
```

There is no draft stage: everything in `catalog.json` is live once deployed, and only promoted
content is written. The reviewer named in `--reviewed-by` is recorded in the commit and the pull
request that publish the catalog, not in the document. Every path in the document is relative to
it (`audio/<sha256>.mp3`, `covers/<sha256>.png`); the app resolves them against the URL it read.
Chunk transcripts are not published (the app never shows them). `publish --write` refuses, before
it changes anything, a catalog that names a file the directory lacks. A file the catalog stops
naming survives one more write (a phone that read the previous catalog this run still plays), and
goes on the write after that; make a second write before the deploy to drop it at once. Those
grace files are listed in `retained.json`, committed beside `catalog.json`, so `sync` restores
them on a clean checkout too. `unpublish` refuses a chunk, a session, an id two tables share, and
a meditation or talk a surviving course holds: unpublish the course, or name it too. The Supabase
reads page past PostgREST's `max_rows` cap.

`import-supabase --write` filled the directory once from the Supabase catalog (every `published`
row and the objects they name, each verified against the sha256 in its name). It reads
`SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` from the environment; `check --supabase` compares
the live site with those rows. Both go when the Supabase project does.

The deploy is the coordinator's, from goodparts-backend's `firebase/` (see its README): `sync` first, then
`npx --yes firebase-tools@15.30.2 deploy --only hosting:example-content --project goodparts-prod`.
After it, `check` against the live site, and a Example build plays a session from the hosted URL.

## Checks

```sh
python3 -m unittest discover -s tools/meditation-pipeline -p 'test_*.py'
```

Tests use synthetic audio and mocked ElevenLabs/Storage; they make no paid API calls.
CI runs this command on every change to the tool's `.py` files or `scripts/*.sh`
(`.github/workflows/meditation-pipeline-tests.yml`); its step summary lists
every skipped test with its reason, and a skip for an unexpected reason fails the check.
Run them with `tools/meditation-pipeline/.venv/bin/python` to include the VAD end-to-end
checks, which decode generated audio with the real `ffmpeg` and run the real Silero model
(speech synthesized with macOS `say` where available). Under a Python without `torch` and
`silero-vad`, or without `ffmpeg`, those checks are skipped and the mocked VAD tests still run.
Two checks read files from a goodparts-backend checkout (`GOODPARTS_BACKEND_DIR`, else a sibling
checkout) and skip without one: the Hosting config check and the database integration check.
The optional database integration check starts and stops a disposable local PostgreSQL
instance from the actual catalog table definitions. Put a full PostgreSQL installation
(not just libpq clients) on PATH, then run:

```sh
RUN_POSTGRES_TESTS=1 python3 -m unittest discover -s tools/meditation-pipeline -p 'test_*.py'
```

On Homebrew with PostgreSQL 17, prefix with `PATH="/opt/homebrew/opt/postgresql@17/bin:$PATH"`.
No production database is contacted by these tests.
