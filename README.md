# Meditation Studio

Meditation Studio is a Claude Code plugin that turns a recording or a script into a meditation
course in a plain catalog folder. It bundles a local MCP server (transcription, silence mapping,
voicing, audio editing, catalog writing) with skills that drive it, including a guided
`meditation-journey` that walks you from an idea to a published course and lets you stop and
resume. Every author and voice is one you name; nothing is bundled.

## Install

As a Claude Code plugin:

```text
/plugin marketplace add prokizzle/meditation-studio
/plugin install meditation-studio@meditation-studio
```

With the [skills CLI](https://skills.sh), for Claude Code, Codex, Cursor and other agents:

```bash
npx skills add prokizzle/meditation-studio                              # pick skills and agents
npx skills add prokizzle/meditation-studio --skill meditation-journey   # one skill
npx skills add prokizzle/meditation-studio --all -g                     # every skill, every project
npx skills add prokizzle/meditation-studio --list                       # see what is available
```

The skills CLI installs only the skills. They call the Meditation Studio MCP server, so add it to
your agent as a stdio server (the Claude Code plugin does this for you):

```json
{
  "mcpServers": {
    "meditation-studio": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/prokizzle/meditation-studio", "meditation-studio-mcp"]
    }
  }
}
```

In Claude Code without the plugin:
`claude mcp add meditation-studio -- uvx --from git+https://github.com/prokizzle/meditation-studio meditation-studio-mcp`.

## Setup

- [uv](https://docs.astral.sh/uv/) and Python 3.10 or newer. The plugin starts its server with `uv run`.
- [ffmpeg](https://ffmpeg.org/) and ffprobe on your `PATH`.
- `ELEVENLABS_API_KEY` in your environment, needed to transcribe recordings and to voice scripts. The key is never stored in the repo.

Tools fail before any work starts if the key is unset or ffmpeg is missing, and say what to fix.

## Tools

| Tool | What it does |
| --- | --- |
| `process_recording` | Transcribe a recording, map speech and silence, draft sections. Starts a job. |
| `voice_script` | Voice a JSON list of sections with a named voice. Starts a resumable job. |
| `edit_audio` | Cut a recording into one mp3 per segment, levelled to -16 LUFS. |
| `build_course` | Validate a manifest and merge it into the catalog folder. Dry run unless `write` is true. |
| `job_status` | State, progress, result and error of a job. |

Long work runs as a job: the tool returns a job id at once and you poll `job_status`. Nothing
writes the catalog unless you pass `write=True`.

## Skills

- `meditation-journey`: a guided, resumable journey in eight phases that runs the other skills in order, asks before each decision and keeps a tracker.
- `process-recording`: from a recording to sections, trimmed and levelled.
- `write-script`: a script for a listener and a length, then voiced in a named voice.
- `build-course`: order manifests into a course and write it to the catalog.

## Formats

The manifest and `catalog.json` formats are frozen at schema 1: see [docs/FORMATS.md](docs/FORMATS.md).
The process-recording and build-course skills ship a copy at `references/FORMATS.md`, so they work
when installed or copied outside this repo. Edit `docs/FORMATS.md` and copy it there; a test fails
if the copies differ.

## Development

```bash
uv sync --locked
uv run pytest -q
uv run python scripts/check-skills.py
```

Tests use fakes and never call the network.

The skills check and two tests also scan for names that must not appear in this repo. The list is
not committed: set `MEDITATION_STUDIO_FORBIDDEN` (comma-separated, case-insensitive regexes) or put
one entry per line in a git-ignored `.forbidden-names` file. Without either, those checks are skipped.

## License

AGPL-3.0-only. Copyright Nick Prokesch. See [LICENSE](LICENSE).

## Credits

The `meditation-journey` skill is inspired by the guided journeys in
[wondelai/skills](https://github.com/wondelai/skills). No text was copied.
