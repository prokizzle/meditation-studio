# Meditation Studio: skills and an MCP connector for meditation content

Date: 2026-12-27. Status: approved approach and design (short design).

## Intent

A public repository, `prokizzle/meditation-studio`, that lets an agent produce meditation content end
to end: from a recording or a script to a course in a plain catalog folder. It replaces the private
macOS app Meditation Studio (`prokizzle/awareness-studio`) with agent tooling. It is a portfolio piece
that shows agent tooling around a real content pipeline, and a tool Nick can use himself.

## Goals

- Installable as a Claude Code plugin; the `skills/` folder also works on its own for other agents.
- A local MCP server whose tools wrap the existing Python pipeline:
  - transcribe a recording into timestamped segments (`transcribe.py`, ElevenLabs Scribe);
  - find speech and silence (`vad.py`, Silero VAD);
  - trim and split audio at given times (the `scripts/*.sh` ffmpeg helpers);
  - synthesize a script in a voice the user names (`tts.py`, ElevenLabs);
  - write a course into a catalog folder: `catalog.json` plus content-hash-named audio and covers
    (generalized from `static_catalog.py`).
- Skills that run the steps end to end, written for any author:
  - process a recording into a reviewed meditation (rewrite of the private `process-meditation`);
  - plan and build a course from meditations (rewrite of `generate-course`);
  - write a meditation script and voice it (new; takes the place of `generate-templates`);
  - `meditation-journey`: a guided, resumable journey that runs the others in order (below).
- The pipeline's commit history comes with it.

## Who it is for (jobs-to-be-done)

The job: someone has a recording, a script or only an idea, and wants it in front of listeners as a
clean, sectioned course without an afternoon in an audio editor. Today they do it by hand (Audacity,
Descript), used the private Mac app, or don't do it. Nick is the one proven user; other teachers are
an assumption. So the journey starts from what the person brings, not from the tools.

## The meditation journey

A skill, `meditation-journey`, modelled on the guided journeys in
[wondelai/skills](https://github.com/wondelai/skills) (credited as inspiration; no text copied). It
asks before every decision, records each choice, and keeps a tracker,
`docs/MEDITATION-JOURNEY-PLAN.md`, in the user's project so it can stop and resume. A user with a
concrete question gets a direct answer instead of the journey.

| Phase | What it settles | Uses |
|---|---|---|
| 1. Listener and purpose | who it is for, what it should do for them, length | conversation |
| 2. Source | recording, script or idea | conversation |
| 3. Script | the words, if there is no recording | script skill |
| 4. Voice | record it, or synthesize in a named voice | `voice_script` |
| 5. Process | transcript, speech and silence, draft sections, trims | `process_recording` |
| 6. Review (gate) | a person listens and approves each section; never skipped | conversation |
| 7. Course | order, titles, cover, course metadata | course skill |
| 8. Catalog | dry run, then write the catalog folder | `build_course` |

## Non-goals

- No GUI. Meditation Studio stays private and is archived.
- No Supabase publisher in v1. `publish.py` is built on the previous catalog's tables
  (tables and ids named after the old catalog); it stays where it is until a generic schema exists.
- No local speech-to-text or text-to-speech engine in v1; ElevenLabs is the only provider.

## Anti-goals

- No material from the previous catalog's author: no transcripts, style guide, voice, catalog, course names or defaults.
  Every author and voice is named by the operator.
- No secrets in the repository. API keys come from the environment (`ELEVENLABS_API_KEY`).
- Nothing that publishes to a live service without an explicit flag; catalog writes are dry runs
  unless asked to write, as `static_catalog.py --write` does today.

## Constraints

- AGPL-3.0, copyright Nick Prokesch, commits under nick@prokes.ch.
- Python 3.10+, the existing hash-locked `requirements.txt`, ffmpeg on PATH; macOS 14+ on Apple
  silicon for the locked torch.
- Tool names, skills and docs must not name third-party MCP servers (the rule
  `claude-code-plugins` enforces).

## Approaches considered

1. **Plugin plus local MCP server around the Python pipeline (chosen).** Reuses tested code; the
   MCP server is a thin layer; skills hold the editorial judgment.
2. **Port the Swift app's engine into a Swift MCP server.** Keeps WhisperKit (local transcription)
   but means porting the Firebase-bound app and re-testing it; much more work for the same tools.
3. **Skills only, calling the pipeline's command-line scripts through the shell.** Least code, but
   every agent has to know the CLI flags and parse output; no typed tools for other MCP clients.

Picked 1: it builds on what is already public and tested, and the tools stay usable from any MCP
client.

## Decided shape

- **History:** extract `tools/meditation-pipeline/` from public `becomingone` with
  `git filter-repo`, keeping its commits, as the base of the new repo; then remove the folder and its
  CI workflow (`.github/workflows/meditation-pipeline-tests.yml`) from `becomingone` in one commit.
- **Layout:** `pipeline/` (the moved Python modules and tests), `mcp/` (the server),
  `skills/<name>/SKILL.md`, `.claude-plugin/plugin.json` (declares the skills and the MCP server),
  `README.md`, `LICENSE`.
- **MCP server:** Python, official `mcp` SDK, stdio transport, started by the plugin. A few broad
  tools rather than one per command-line flag: `process_recording` (transcribe plus speech and
  silence, returning draft sections), `voice_script`, `edit_audio` (split and trim),
  `build_course` (catalog folder, dry run unless told to write) and `job_status`. Tools take file
  paths and return JSON.
- **Long work runs as jobs.** Transcribing or voicing a long file can outlast an MCP client's wait
  for one call, so those tools start a job and return its id; `job_status` reports progress and the
  result. A half-finished batch resumes: finished chunks are kept by content hash and skipped.
- **Frozen first:** the catalog format, the per-meditation manifest and the tool names are the
  decisions that are expensive to change. They are written down, with tests, before anything builds
  on them.
- **Provider seam:** ElevenLabs sits behind two functions, transcribe and synthesize, so a local
  engine can be added later without touching the tools. Every ElevenLabs call has a timeout.
- **Catalog:** the static catalog writer loses the old catalog name (its id prefix, its content
  site and bucket, the default site directory). The id prefix and catalog folder live in one setting
  that the operator passes, instead of being spread through the code.

## Also decided: wondelai/skills in Nick's own setup

Separately from this repo, the ten wondelai/skills plugins (MIT) were installed from their own
marketplace into Nick's Claude Code at user scope on 2026-12-27. They stay out of
`claude-code-plugins`, which holds only skills Nick wrote.

## Left to the builder

- Exact tool names and argument schemas.
- Whether the plugin's MCP command uses `uv run` or the repo's venv.
- Whether to list the plugin in the `prokizzle-skills` marketplace in `claude-code-plugins`.
- Skill wording, within the anti-goals above.
