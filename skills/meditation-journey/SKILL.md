---
name: meditation-journey
description: Use when the user wants to be guided end to end from an idea, script or recording to a published meditation course, stopping and resuming as they like.
---

# Meditation journey

A guided, resumable journey in eight phases. It runs the other skills in order. It asks before every
decision and records each choice in a tracker, so the user can stop and pick up later.

If the Meditation Studio tools (`process_recording`, `voice_script`, `edit_audio`, `build_course`,
`job_status`) are not available, the MCP server is not installed. Tell the user to install the
plugin, or to add the server as the README at https://github.com/prokizzle/meditation-studio
describes, and stop.

## First: a direct question gets a direct answer

If the user asks something concrete ("how do I trim this file?", "what does the manifest need?"),
answer it. Do not start the journey. Offer it only when they want the whole path.

## The tracker

Keep `docs/MEDITATION-JOURNEY-PLAN.md` in the user's project. If it exists, read it and resume at the
first phase that is not `done` or `skipped`. If not, create it with one line per phase.

Each phase has one status: `pending | in-progress | done | skipped: reason`. Update the file as soon as
a phase changes, and write down each decision the user made under its phase.

## Rules

- Ask before every decision. Do not choose a voice, a title, an author or an order for the user.
- Record the answer in the tracker, then go on.
- Phase 6 (review) can never be skipped. If the user asks to skip it, say it is the gate before
  anything is published, and offer to make it quick.
- Any other phase may be skipped, with a reason written in the tracker.

## Phases

**Phase 1: Listener and purpose.** Who is it for, what should it do for them, how long. Conversation
only.

**Phase 2: Source.** A recording, a script, or only an idea. If it is a recording, skip Phases 3 and 4
with the reason "recording supplied".

**Phase 3: Script.** Words for the meditation, if there is no recording. Follow the write-script skill.

**Phase 4: Voice.** Record it, or synthesize in a voice the user names. To synthesize, call the
`voice_script` tool and poll the `job_status` tool.

**Phase 5: Process.** Transcript, speech and silence, draft sections and trims. Follow the
process-recording skill: the `process_recording` tool, then the `edit_audio` tool.

**Phase 6: Review (gate).** A person listens and approves each section, one at a time. Nothing moves
on until every section is approved. Never skipped.

**Phase 7: Course.** Order, titles, cover and course metadata. Ask for the author; never assume one.
Follow the build-course skill.

**Phase 8: Catalog.** Dry run first with the `build_course` tool, then write the catalog folder only
after an explicit yes.

## Ending

When Phase 8 is done, tell the user where the catalog folder is and mark the tracker complete.

Inspired by the guided journeys in wondelai/skills: https://github.com/wondelai/skills
