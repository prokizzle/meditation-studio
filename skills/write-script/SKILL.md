---
name: write-script
description: Use when the user wants a meditation script written for a listener and a length, then voiced in a named voice.
---

# Write a script and voice it

Write the words, then synthesize them. The `voice_script` tool needs `ELEVENLABS_API_KEY` in the
environment and ffmpeg on the PATH.

If the Meditation Studio tools (`process_recording`, `voice_script`, `edit_audio`, `build_course`,
`job_status`) are not available, the MCP server is not installed. Tell the user to install the
plugin, or to add the server as the README at https://github.com/prokizzle/meditation-studio
describes, and stop.

## Steps

1. Ask who the listener is, what the meditation should do for them, and the length in minutes. Ask
   about tone and anything to avoid. Ask who the author is; never assume a name.
2. Draft the script in sections, each a few short paragraphs, with a plain function: `intro`, `body`,
   `rescue` (a way back if the listener is overwhelmed) or `closing`. Show the draft and revise until
   the user approves it.
3. Keep pacing notes out of the spoken text. Pauses, breaths and timing go in a separate notes file or
   column, never inside the text that is synthesized. The text in each section is read aloud word for
   word.
4. Ask which voice to use. The user names it; do not pick one. If the name is not in their account the
   tool fails before making any audio, and says which voice it could not find.
5. Write the approved sections to a JSON file: a list of `{"text": "..."}` objects.
6. Call the `voice_script` tool with `sections_path`, `voice` and `out_dir`. It returns a job id at
   once.
7. Poll the `job_status` tool until done. If it stops halfway, run the same call again: chunks already
   on disk are skipped and the rest are finished.
8. Tell the user where the audio is and that the next step is review: they should listen to every
   section before it goes into a course.

## Rules

- Never ship audio nobody has listened to.
- The voice is always the one the user named.
