# Example Awareness Training content

Migrated from `awareness-apps/.claude/skills/{process-meditation,generate-course,generate-templates}`
and `awareness-tools/meditation-pipeline` on 2026-09-13. The original pipeline's
Firebase publisher is replaced with a Supabase publisher for this monorepo's catalog.
The seven plain-text source transcripts and the teacher's style guide are included.

## Setup

Run from the GoodParts repository root. Python dependencies stay inside this tool;
there is no app dependency or lockfile change. Install ffmpeg (includes ffprobe)
and PostgreSQL's `psql` client through your usual system package manager.

```sh
python3 -m venv tools/meditation-pipeline/.venv
tools/meditation-pipeline/.venv/bin/pip install -r tools/meditation-pipeline/requirements.txt
```

Provide `ELEVENLABS_API_KEY` in the environment for transcription/TTS. For publishing,
provide `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and `DATABASE_URL` for the **same**
GoodParts Supabase project. Do not copy credentials from the old repository.
`DATABASE_URL` needs catalog write privileges; `publish.py` parses it into the discrete
libpq `PGHOST`/`PGPORT`/`PGUSER`/`PGPASSWORD`/`PGDATABASE` environment variables (and
`PGSSLMODE`, if the URL sets `sslmode`) that `psql` actually reads, never passing the raw
URI through `PGDATABASE` or as a command-line argument. The URL must include a database
name; publishing fails fast if it does not. Keep credentials out of manifests and source
control.

## Workflows

The canonical skills live in `.agents/skills/`; `.claude/skills/` links to those same files.

- `process-meditation`: recording → timestamped transcription → reviewed sections → normalized audio.
- `generate-course`: outline → scripts in the teacher's style → ElevenLabs audio → ordered course.
- `generate-templates`: reusable intros, techniques, practice, rescues and closings.

`tts.py --voice "Example Teacher" --sections sections.json -o output/chunks/` accepts
an array of `{ "name": "Settling", "text": "All right..." }`. The default model is
`eleven_multilingual_v2`; `--stability`, `--similarity`, and `--style` configure delivery.
Voice names are resolved against the connected ElevenLabs account, not hardcoded IDs.
Bracketed pacing notes belong in review copy, never in TTS input. Store desired pauses
in the manifest; the current catalog does not automatically apply those notes.

`transcribe.py recording.mp3 -o transcript.json` uses Scribe v2. Outputs and VAD
boundaries use milliseconds. [ElevenLabs word timestamps](https://elevenlabs.io/docs/api-reference/speech-to-text/convert)
arrive in seconds and are converted before grouping. `vad.py recording.mp3 -o vad.json`
is optional. It decodes, downmixes and resamples the recording to 16 kHz mono with the
system `ffmpeg`, then runs Silero VAD from the `silero-vad` PyPI package pinned in
`requirements.txt`. Nothing is downloaded from GitHub at run time, and neither `torchaudio`
nor TorchCodec is used, so no `DYLD_*` library path is needed. Keep `silero-vad` installed
**without extras**: `silero-vad[audio]` and `silero-vad[all]` pull `torchaudio<2.10` and
`torchcodec` back in. PyTorch may print two harmless warnings on stderr: "Failed to
initialize NumPy", since NumPy is not a dependency, and a `FutureWarning` that
`torch.jit.load` is deprecated, which is how `silero-vad` 6.2.3 loads its model. That
deprecation is why `requirements.txt` caps `torch` below 2.15. If `ffmpeg` is missing, `vad.py` exits with an install hint;
the process-meditation skill's `--skip-vad` skips this step.

## Manifest and publishing

Use `output/<content-name>/manifest.json` as the editable source of truth. Audio paths
are relative to the manifest. Keep IDs stable for updates; all IDs use the `example-`
prefix to avoid collisions with the existing catalog. A course manifest contains its
**complete ordered list** of meditations, not an append operation.

```json
{
  "course": {"id": "example-foundations", "title": "Awareness Foundations", "description": "A progressive practice."},
  "meditations": [{
    "id": "example-foundations-day-1",
    "author": "Example Teacher",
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

```sh
# Validates every file and measures actual MP3 durations; no network or credentials needed.
python3 tools/meditation-pipeline/publish.py "tools/meditation-pipeline/output/<content-name>/manifest.json" --url https://PROJECT.supabase.co

# After reviewing the exact target and content, write the same manifest as drafts:
python3 tools/meditation-pipeline/publish.py "tools/meditation-pipeline/output/<content-name>/manifest.json" --live

# After Nick and the teacher have heard the drafts in the app, publish them (a course brings its
# meditations, a meditation its sections), or take published content back to draft:
python3 tools/meditation-pipeline/publish.py --promote example-<course-id> --reviewed-by "<who reviewed>" --live
python3 tools/meditation-pipeline/publish.py --unpublish example-<course-id> --live
```

The dry run prints the exact catalog rows. The live run uploads hash-addressed MP3s to the
private `example-content` bucket and atomically upserts `meditations`, `chunks`, and `courses` using `psql`. Re-running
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

## Checks

```sh
python3 -m unittest discover -s tools/meditation-pipeline -p 'test_*.py'
```

Tests use synthetic audio and mocked ElevenLabs/Storage; they make no paid API calls.
Run them with `tools/meditation-pipeline/.venv/bin/python` to include the VAD end-to-end
checks, which decode generated audio with the real `ffmpeg` and run the real Silero model
(speech synthesized with macOS `say` where available). Under a Python without `torch` and
`silero-vad`, or without `ffmpeg`, those checks are skipped and the mocked VAD tests still run.
The optional database integration check starts and stops a disposable local PostgreSQL
instance from the actual catalog table definitions. Put a full PostgreSQL installation
(not just libpq clients) on PATH, then run:

```sh
RUN_POSTGRES_TESTS=1 python3 -m unittest discover -s tools/meditation-pipeline -p 'test_*.py'
```

On Homebrew with PostgreSQL 17, prefix with `PATH="/opt/homebrew/opt/postgresql@17/bin:$PATH"`.
No production database is contacted by these tests.
