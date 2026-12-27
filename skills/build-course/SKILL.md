---
name: build-course
description: Use when the user has one or more meditation manifests and wants them ordered into a course and written to a catalog folder.
---

# Build a course

Combine meditations into one course and publish it to a catalog folder. The catalog is plain files:
`catalog.json` plus audio and covers named by content hash.

If the Meditation Studio tools (`process_recording`, `voice_script`, `edit_audio`, `build_course`,
`job_status`) are not available, the MCP server is not installed. Tell the user to install the
plugin, or to add the server as the README at https://github.com/prokizzle/meditation-studio
describes, and stop.

## Ask first

Ask, one question at a time, and wait for each answer:

1. Which meditations, and in what order. A course lists its complete ordered meditations each time.
2. A title and a short description for the course; a title for each meditation.
3. Metadata: themes, a cover image path (1024 x 1024 PNG) for the course and each meditation if there
   are any.
4. The author. Always ask, never assume or fill one in. Every meditation needs one.
5. The catalog folder and the id prefix (lower-case words ending in a hyphen, such as `demo-`). The
   operator names both.
6. Who reviewed the content. This is the `reviewed_by` value.

## Build

1. Write or update the manifest as described in `references/FORMATS.md` in this skill's folder.
   Keep ids stable so a republish updates rather than duplicates.
2. Call the `build_course` tool with `manifest_path`, `catalog_dir`, `id_prefix` and `reviewed_by`, and
   leave `write` unset. This is a dry run. It reports the ids added, changed and removed, and the files
   it would write or delete.
3. Show the dry-run result in plain words. If validation fails, show the error as written, fix the
   manifest with the user, and dry-run again.
4. Ask: "Write this to the catalog?" Only after the user says yes, call `build_course` again with the
   same arguments and `write: true`.
5. Run it once more without `write` to confirm nothing would change. Report the result.

## Rules

- Never pass `write: true` on the first call, and never without an explicit yes in this conversation.
- Never publish anything but the files the dry run listed.
