---
name: process-recording
description: Use when the user has a meditation recording and wants it transcribed, divided into sections, trimmed and leveled, ready for a course.
---

# Process a recording

Turn one recording into reviewed sections and a manifest. The tools need `ELEVENLABS_API_KEY` in the
environment and ffmpeg on the PATH. If either is missing, the tool says what to set or install; tell the
user and stop.

If the Meditation Studio tools (`process_recording`, `voice_script`, `edit_audio`, `build_course`,
`job_status`) are not available, the MCP server is not installed. Tell the user to install the
plugin, or to add the server as the README at https://github.com/prokizzle/meditation-studio
describes, and stop.

## Steps

1. Ask for the audio file path and an output folder (suggest `output/<content-name>/`). Ask who the
   author is. Never assume a name.
2. Call the `process_recording` tool with `audio_path` and `out_dir`. It returns a job id at once.
   Long recordings take minutes; do not wait on the call.
3. Poll the `job_status` tool with that id until the state is done or failed. Tell the user the progress
   message each time it changes. On failure, show the error as written and ask what to do.
4. Show the draft sections: name, start and end time, and the transcript text. The result also lists
   `durationMs`. Draft boundaries are guesses placed in long silences, so say so.
5. Review, one section at a time. Ask the user to listen and say: keep, rename, move a boundary, or
   merge. Apply each change to the list of `{startMs, endMs}` segments. Do not move on until the user
   approves every section.
6. Call the `edit_audio` tool with `audio_path`, the approved `segments` and `out_dir`. It cuts one mp3
   per segment and levels each to -16 LUFS; pass `normalize: false` only if the user asks.
7. Write the manifest at `<out_dir>/manifest.json` following `references/FORMATS.md` in this
   skill's folder: one meditation, a section per segment with its `id`, `function` (`intro`, `body`,
   `rescue` or `closing`), `transcript` and relative `audio` path. Set `author` from the user's answer. Ask for the id prefix before inventing
   ids.
8. Offer the next step: the build-course skill, which publishes the manifest.

## Rules

- Nothing here writes a catalog. That is the build-course skill, and it starts with a dry run.
- Keep the user's words as spoken in the transcript. Fix a transcript only when the user says to.
- If the user already knows the section times, skip the draft and go to step 6.
