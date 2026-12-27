# Formats

Two formats are frozen at **schema 1**: the manifest an operator writes for a course, and the
`catalog.json` the catalog writer produces from it. A change to either needs a new schema number
and a migration note here. `catalog.json` gains no new required fields within schema 1.

Code: `src/meditation_studio/manifest.py` (validation, `prepare`) and
`src/meditation_studio/catalog.py` (the writer). Tests: `tests/test_formats.py`,
`tests/test_catalog.py`.

## Settings

Every catalog operation takes one `CatalogSettings`:

| Field | Meaning |
|---|---|
| `catalog_dir` | The catalog folder. |
| `id_prefix` | What every content id starts with, such as `demo-`: lower-case words joined and ended by hyphens. |
| `base_url` | Where the folder is served. Only `sync` and `check` need it. |

The command line takes the same three as `--catalog-dir`, `--id-prefix` and `--base-url`.

```sh
python -m meditation_studio.catalog --catalog-dir DIR --id-prefix demo- \
    publish manifest.json --reviewed-by "<who reviewed>" [--write]
python -m meditation_studio.catalog --catalog-dir DIR --id-prefix demo- unpublish demo-course-id [--write]
python -m meditation_studio.catalog --catalog-dir DIR --id-prefix demo- --base-url URL sync
python -m meditation_studio.catalog --catalog-dir DIR --id-prefix demo- --base-url URL check
```

Nothing is written without `--write` (`write=True` in code). Without it, `publish` and
`unpublish` return and print what they would do: the ids added, changed and removed, and the
files written or deleted. Writing the same manifest twice changes nothing the second time.

## Manifest

Use `output/<content-name>/manifest.json` as the editable source of truth. Audio and cover paths
are relative to the manifest and must stay inside its folder. Keep ids stable for updates. Every
id starts with the id prefix and uses lower-case letters, digits and hyphens; an id is used once
in a manifest. A course lists its **complete ordered** meditations, not an append.

Every meditation and talk needs an author: set `author` at the top level, or on the meditation or
talk. No name is ever filled in for you.

```json
{
  "course": {"id": "demo-foundations", "title": "Foundations", "description": "A progressive practice.",
             "cover": "art/course.png"},
  "author": "<teacher name>",
  "source": "recorded",
  "meditations": [{
    "id": "demo-foundations-day-1",
    "source": "recorded",
    "cover": "art/day-1.png",
    "metadata": {"suggestedTitle": "Day 1: Noticing", "themes": ["awareness", "grounding"]},
    "sections": [{
      "id": "demo-foundations-day-1-intro",
      "function": "intro",
      "transcript": "All right, let's settle in.",
      "audio": "day-1/001.mp3"
    }]
  }],
  "templates": [],
  "sessions": []
}
```

- `meditations[].sections[]`: `id`, `function` (`intro`, `body`, `rescue` or `closing`; `isRescue:
  true` means `rescue`), `transcript` (not empty) and `audio` (an `.mp3`) are required.
- `templates` are sections with no meditation (`meditation_id` null); a template cannot be `deeper`.
- A manifest needs meditations, talks or templates.
- `source` is `recorded` or `ai_voice`, set per section, per meditation or for the manifest (the
  nearest wins; default `recorded`). A meditation's sections share its source, and a course holds
  one source throughout, talks included.

### Chunk tags

Each section may carry these tags; each is checked before anything is written.

| Section field | Values (default) |
|---|---|
| `source` | `recorded` or `ai_voice` |
| `phase` | a lower-case word (none) |
| `themes` | list of lower-case words, such as `self_compassion` (`[]`) |
| `depth` | `standard` or `deeper` (`standard`) |
| `wrapGroup`, `wrapRole` | a group name, and `check_in`, `permission`, `deeper` or `grounding` (none) |
| `stretchable` | `true` or `false` (`false`) |
| `courseOnly` | `true` or `false` (`false`) |
| `healthFlag` | `claim` or `topic` (none) |

A `deeper` section names its `wrapGroup` with `wrapRole: "deeper"`, and its group needs a
`check_in` and a `permission` section before it and a `grounding` section after it, in the same
meditation. `depth` is `deeper` exactly when `wrapRole` is `deeper`.

### Sessions, talks and cover art

A course may be a list of sessions. Each plays an optional **talk** whole, then one meditation of
the same manifest, and carries a notice.

```json
"sessions": [{
  "order": 1, "id": "demo-foundations-session-1", "title": "Session 1", "description": "Optional.",
  "talk": {"id": "demo-foundations-talk-1", "title": "Talk 1", "audio": "audio/talk-1.mp3", "cover": "art/talk-1.png"},
  "meditationId": "demo-foundations-day-1",
  "notice": "The notice a listener reads first.",
  "cover": "art/session-1.png"
}]
```

- Sessions need a `course`. `order` runs 1..n, each once; sessions play in that order.
- `id`, `title`, `meditationId` and `notice` are required; `description`, `talk` and `cover` are not.
- Each meditation is in exactly one session, and each session's meditation ends on a grounding
  chunk: its last section has `"groundingEnd": true` or `"wrapRole": "grounding"`.
- A talk is one MP3 played whole, never split into `sections`. It becomes a `talks` row, not a
  meditation. Its `author` and `source` default like a meditation's.
- The course's `meditation_ids` lists the sessions' meditations in session order.
- Covers are 1024 x 1024 PNG files. A republish that names no cover keeps the one the row had.

### Listed duration

A meditation built from two or more chunks is listed at its speech plus 5 seconds between chunks
plus 13 seconds for the closing bell, and never under 600 seconds. A one-section meditation and a
talk keep their recorded length (measured with `ffprobe`, rounded, at least 1 second).

## catalog.json (schema 1, frozen)

```json
{
  "schema": 1,
  "catalog": "demo",
  "generated_at": "2026-12-27T10:00:00+00:00",
  "meditations": [], "chunks": [], "courses": [], "talks": [], "course_sessions": []
}
```

- `schema` is `1`. `catalog` is the id prefix without its closing hyphen; a catalog folder holds
  one prefix, and reading it with another is refused. `generated_at` changes only when the content does.
- Tables are lists of rows, sorted by `id` (chunks by meditation, order and id; sessions by
  course, order and id). Every row has every column below; a missing value is `null`.

| Table | Columns |
|---|---|
| `meditations` | `id`, `title`, `theme`, `has_chunks`, `duration`, `audio_url`, `cover_asset`, `mantra`, `author`, `ambient_url`, `ambient_label` |
| `chunks` | `id`, `meditation_id`, `order_index`, `function`, `audio_url`, `duration` |
| `courses` | `id`, `title`, `meditation_ids`, `description`, `cover_asset`, `sort_order`, `published_at` |
| `talks` | `id`, `title`, `author`, `duration`, `audio_url`, `cover_asset` |
| `course_sessions` | `id`, `course_id`, `order_index`, `title`, `description`, `talk_id`, `meditation_id`, `notice`, `cover_asset` |

- Transcripts are never in `catalog.json`.
- Every id starts with the id prefix. An id is unique within its table.
- `audio_url` is `audio/<sha256>.mp3` and `cover_asset` is `covers/<sha256>.png`, relative to the
  catalog's URL; the sha256 is of the file's bytes. Chunks and talks need `audio_url`; a
  meditation with `has_chunks` false needs one too.
- References resolve: a chunk's `meditation_id`, a course's `meditation_ids`, a session's
  `course_id`, `meditation_id` and `talk_id` name rows in the matching table.
- A course keeps its first `published_at` across republishes.

### Writing and files

- Publishing replaces rows of the same id, and replaces a published course's sessions, a
  published meditation's chunks and the talks no session holds. Unpublishing a course removes its
  sessions, its talks and meditations (unless another course holds them) and their chunks.
  A session or chunk id, an id two tables share, and a meditation or talk a surviving course holds
  are refused.
- `retained.json` lists files the catalog no longer names that survive one more write (a listener
  who read the previous catalog still plays). The write after that deletes them.
- The writer refuses an invalid catalog, and a catalog that names a file neither in the folder nor
  in the write, before it changes anything.
