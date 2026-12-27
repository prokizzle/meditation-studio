"""The per-course manifest format: validation and measurement, before anything is written.

`prepare` reads a manifest (see docs/FORMATS.md), checks every rule, measures the audio with
ffprobe and returns the rows a catalog is built from, plus the files those rows name. Nothing is
written here. Frozen at schema 1: see docs/FORMATS.md before changing a rule.
"""
import hashlib
import math
from pathlib import Path
import re
import subprocess


def identifier(value, id_prefix):
    if not isinstance(value, str) or not re.fullmatch(re.escape(id_prefix) + r"[a-z0-9-]+", value):
        raise ValueError(f"Content IDs must start with {id_prefix} and use lowercase letters, digits, "
                         f"hyphens: got {value!r}")
    return value


def required_text(value, name="text"):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected nonempty {name}")
    return value


def duration(path):
    seconds = float(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", str(path),
    ], text=True))
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"Invalid audio duration: {path}")
    return max(1, round(seconds))


# A chunk-built meditation runs at least 10 minutes, chunks plus the silences a player spreads
# between them. Its duration is the session length, so the catalog lists it at no less.
# Whole-audio meditations and talks keep their recorded length.
CHUNK_SESSION_FLOOR_SECONDS = 600
# A one-section meditation keeps its recorded length: a player adds silence only between chunks,
# so it cannot play past the speech.
MIN_FLOORED_CHUNKS = 2
# At least five seconds of silence between two chunks, so a meditation whose speech leaves less
# room runs longer than its speech, and is listed at that length.
MIN_CHUNK_GAP_SECONDS = 5
# The closing bell's room, its gap and its 8 s ring, kept whether the listener's bell rings or not.
CLOSING_BELL_RESERVE_SECONDS = 13

SOURCES = ("recorded", "ai_voice")
DEPTHS = ("standard", "deeper")
WRAP_ROLES = ("check_in", "permission", "deeper", "grounding")
HEALTH_FLAGS = ("claim", "topic")
# A phase or a theme: a lower-case word.
WORD = r"[a-z][a-z_]*"


def choice(value, allowed, name):
    if value not in allowed:
        raise ValueError(f"Invalid {name}: {value!r} (expected one of {', '.join(allowed)})")
    return value


def flag(value, name):
    if not isinstance(value, bool):
        raise ValueError(f"Invalid {name}: expected true or false")
    return value


def chunk_tags(section, default_source):
    """The tag columns of one chunk, from its manifest section."""
    phase = section.get("phase")
    if phase is not None and (not isinstance(phase, str) or not re.fullmatch(WORD, phase)):
        raise ValueError(f"Invalid phase: {phase!r} (a lower-case word)")
    themes = section.get("themes", [])
    if not isinstance(themes, list) or not all(isinstance(t, str) and re.fullmatch(WORD, t) for t in themes):
        raise ValueError(f"Invalid themes: {themes!r} (a list of lower-case words)")
    depth = choice(section.get("depth", "standard"), DEPTHS, "depth")
    group, role = section.get("wrapGroup"), section.get("wrapRole")
    if (group is None) != (role is None) or (role is not None and role not in WRAP_ROLES) \
            or (depth == "deeper") != (role == "deeper"):
        raise ValueError(f"Invalid wrap for {section.get('id')}: a deeper chunk names its wrapGroup with "
                         f"wrapRole deeper; its group's chunks take check_in, permission or grounding")
    health = section.get("healthFlag")
    if health is not None:
        choice(health, HEALTH_FLAGS, "health flag")
    return {
        "source": choice(section.get("source", default_source), SOURCES, "source"),
        "phase": phase, "themes": themes, "depth": depth,
        "wrap_group": group, "wrap_role": role,
        "stretchable": flag(section.get("stretchable", False), "stretchable"),
        "course_only": flag(section.get("courseOnly", False), "courseOnly"),
        "health_flag": health,
    }


def check_wrapping(chunks):
    """Rule 1: every deeper chunk has its group's check_in and permission before it and grounding after."""
    for deep in (c for c in chunks if c["depth"] == "deeper"):
        if deep["meditation_id"] is None:
            raise ValueError(f"A template cannot be deeper: {deep['id']}")
        group = [c for c in chunks if c["meditation_id"] == deep["meditation_id"] and c["wrap_group"] == deep["wrap_group"]]
        before = {c["wrap_role"] for c in group if c["order_index"] < deep["order_index"]}
        after = {c["wrap_role"] for c in group if c["order_index"] > deep["order_index"]}
        if not {"check_in", "permission"} <= before or "grounding" not in after:
            raise ValueError(f"Deeper chunk {deep['id']} is not wrapped: needs check_in and permission "
                             f"before it and grounding after it, in group {deep['wrap_group']}")


# Cover art is a square PNG at the App Store artwork size.
COVER_SIZE = (1024, 1024)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def inside(directory, relative, what):
    """The file a manifest names, which must stay inside the manifest's own directory."""
    path = (directory / relative).resolve()
    # resolve() collapses '..' and symlinks; require the result to still be inside the manifest's
    # own directory before it is read, hashed, or copied into the catalog.
    if not path.is_relative_to(directory):
        raise ValueError(f"{what} path escapes manifest directory: {relative}")
    return path


def png_size(path):
    """(width, height) from a PNG's IHDR, or None when the file is not a PNG."""
    with open(path, "rb") as handle:
        head = handle.read(24)
    if len(head) < 24 or head[:8] != PNG_SIGNATURE or head[12:16] != b"IHDR":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def ends_on_grounding(chunks, section):
    """A session's meditation ends on a grounding chunk: the groundingEnd tag or a grounding wrap role."""
    tag = section.get("groundingEnd", False)
    if not isinstance(tag, bool):
        raise ValueError("Invalid groundingEnd: expected true or false")
    return tag or chunks[-1]["wrap_role"] == "grounding"


def session_duration(chunk_durations):
    """A chunk-built meditation's listed length: from two chunks, its speech plus the minimum gaps
    and the closing bell's room, floored at 10:00; a lone chunk, its speech."""
    speech = sum(chunk_durations)
    if len(chunk_durations) < MIN_FLOORED_CHUNKS:
        return speech
    gaps = MIN_CHUNK_GAP_SECONDS * (len(chunk_durations) - 1)
    return max(CHUNK_SESSION_FLOOR_SECONDS, speech + gaps + CLOSING_BELL_RESERVE_SECONDS)


def hashed_path(data, kind):
    """The catalog-relative path of a file's bytes: its sha256 names it."""
    folder, suffix = ("audio", "mp3") if kind == "mp3" else ("covers", "png")
    return f"{folder}/{hashlib.sha256(data).hexdigest()}.{suffix}"


def prepare(manifest, directory, id_prefix):
    """Validate the whole bundle and measure audio before anything is written.

    Returns (rows, files): rows maps meditations, talks, chunks, courses and sessions to lists of
    dicts; files maps each catalog-relative path (audio/<sha256>.mp3, covers/<sha256>.png) that
    the rows name to the file it comes from.
    """
    directory = directory.resolve()
    default_source = choice(manifest.get("source", "recorded"), SOURCES, "source")
    # No built-in author: each meditation and talk names one, or the manifest's top-level author.
    default_author = manifest.get("author")
    rows = {"meditations": [], "talks": [], "chunks": [], "courses": [], "sessions": []}
    files = {}
    seen = set()
    grounded = {}

    def unique(value):
        value = identifier(value, id_prefix)
        if value in seen:
            raise ValueError(f"Duplicate ID: {value}")
        seen.add(value)
        return value

    def mp3(relative):
        """Name an MP3 by its hash; returns (catalog path, source path)."""
        path = inside(directory, relative, "Audio")
        if path.suffix.lower() != ".mp3" or not path.is_file():
            raise ValueError(f"Missing MP3: {path}")
        relative = hashed_path(path.read_bytes(), "mp3")
        files[relative] = path
        return relative, path

    def cover(relative):
        """Name a 1024x1024 PNG by its hash; None when the manifest names none."""
        if relative is None:
            return None
        path = inside(directory, relative, "Cover")
        if path.suffix.lower() != ".png" or not path.is_file() or png_size(path) is None:
            raise ValueError(f"Cover must be a PNG file: {relative}")
        if png_size(path) != COVER_SIZE:
            raise ValueError(f"Cover must be 1024x1024 pixels: {relative} is {png_size(path)}")
        relative = hashed_path(path.read_bytes(), "png")
        files[relative] = path
        return relative

    def chunks(sections, meditation_id, source):
        if not isinstance(sections, list) or not sections:
            raise ValueError("Each meditation/template bundle needs sections")
        for i, section in enumerate(sections):
            chunk_id = unique(section["id"])
            function = "rescue" if section.get("isRescue") else section["function"]
            if function not in ("intro", "body", "rescue", "closing"):
                raise ValueError(f"Invalid chunk function: {function}")
            audio_url, path = mp3(section["audio"])
            rows["chunks"].append({
                "id": chunk_id, "meditation_id": meditation_id, "order_index": i,
                "function": function, "text": required_text(section["transcript"]),
                "audio_url": audio_url, "duration": duration(path),
                **chunk_tags(section, source),
            })
            if meditation_id is not None and rows["chunks"][-1]["source"] != source:
                raise ValueError(f"Chunk {chunk_id} is {rows['chunks'][-1]['source']} but meditation "
                                 f"{meditation_id} is {source}: a meditation cannot mix recorded and AI-voiced audio")
        if meditation_id is not None:
            own = [c for c in rows["chunks"] if c["meditation_id"] == meditation_id]
            grounded[meditation_id] = ends_on_grounding(own, sections[-1])

    for meditation in manifest.get("meditations", []):
        mid = unique(meditation["id"])
        # Every audio item names its source; a meditation's overrides the bundle default.
        source = choice(meditation.get("source", default_source), SOURCES, "source")
        chunks(meditation["sections"], mid, source)
        metadata = meditation["metadata"]
        rows["meditations"].append({
            "id": mid, "title": required_text(metadata["suggestedTitle"]),
            "theme": ", ".join(metadata.get("themes") or []), "has_chunks": True,
            "duration": session_duration([c["duration"] for c in rows["chunks"] if c["meditation_id"] == mid]),
            "author": required_text(meditation.get("author") or default_author, f"author for {mid}"),
            "source": source,
            # None keeps the cover the row already has (catalog.merge); a manifest never clears one.
            "cover_asset": cover(meditation.get("cover")),
        })
    if manifest.get("templates"):
        chunks(manifest["templates"], None, default_source)
    sessions(manifest, rows, unique, mp3, cover, grounded, default_source)
    if not rows["chunks"] and not rows["meditations"] and not rows["talks"]:
        raise ValueError("Manifest must contain meditations, talks or templates")
    check_wrapping(rows["chunks"])
    if course := manifest.get("course"):
        mids = ([s["meditation_id"] for s in rows["sessions"]] if rows["sessions"]
                else [m["id"] for m in rows["meditations"]])
        if not mids:
            raise ValueError("A course needs meditations")
        course_id = unique(course["id"])
        rows["courses"].append({
            "id": course_id, "title": required_text(course["title"]),
            "description": course.get("description") or "", "meditation_ids": mids,
            "cover_asset": cover(course.get("cover")),
        })
        for session in rows["sessions"]:
            session["course_id"] = course_id
        sources = ({m["source"] for m in rows["meditations"] if m["id"] in mids}
                   | {t["source"] for t in rows["talks"]}
                   | {c["source"] for c in rows["chunks"] if c["meditation_id"] in mids})
        if len(sources) > 1:
            raise ValueError("A course cannot mix recorded and AI-voiced audio")
    return rows, files


def sessions(manifest, rows, unique, mp3, cover, grounded, default_source):
    """A course of sessions, each an optional talk played whole and then a meditation.

    A session's meditation is one of this manifest's meditations, used by one session only, and
    ends on a grounding chunk; every meditation of the manifest is in a session. A talk becomes a
    talks row (whole audio, no chunks), never a meditations row: a player that lists every
    meditation would show a talk on its own. The course's meditation_ids lists the sessions'
    meditations in session order, so a reader that uses only meditation_ids keeps working.
    """
    listed = manifest.get("sessions")
    if listed is None:
        return
    if not manifest.get("course"):
        raise ValueError("Sessions belong to a course: the manifest needs a course")
    if not isinstance(listed, list) or not listed:
        raise ValueError("A sessioned course needs at least one session")
    orders = [s.get("order") for s in listed]
    if not all(isinstance(o, int) and not isinstance(o, bool) for o in orders) \
            or sorted(orders) != list(range(1, len(listed) + 1)):
        raise ValueError(f"Session order must be 1 to {len(listed)}, each once: got {orders}")
    meditations = {m["id"] for m in rows["meditations"]}
    used = set()
    for session in sorted(listed, key=lambda s: s["order"]):
        sid = unique(session["id"])
        mid = session.get("meditationId")
        if mid not in meditations:
            raise ValueError(f"Session {sid}: {mid!r} is not a meditation of this manifest")
        if mid in used:
            raise ValueError(f"Meditation {mid} is in more than one session")
        used.add(mid)
        if not grounded[mid]:
            raise ValueError(f"Session {sid}: meditation {mid} must end on a grounding chunk "
                             f"(groundingEnd: true, or wrapRole grounding, on its last section)")
        notice = session.get("notice")
        if not isinstance(notice, str) or not notice.strip():
            raise ValueError(f"Session {sid} needs its notice")
        rows["sessions"].append({
            "id": sid, "course_id": None, "order_index": session["order"],
            "title": required_text(session.get("title"), "session title"), "description": session.get("description") or "",
            "talk_id": talk(session.get("talk"), rows, unique, mp3, cover, default_source, manifest.get("author")),
            "meditation_id": mid, "notice": notice, "cover_asset": cover(session.get("cover")),
        })
    if missing := sorted(meditations - used):
        raise ValueError(f"Meditation {missing[0]} is in no session: a sessioned course plays every meditation in a session")


def talk(entry, rows, unique, mp3, cover, default_source, default_author=None):
    """A talk: one recording played whole, a talks row; returns its id, or None."""
    if entry is None:
        return None
    tid = unique(entry["id"])
    if "sections" in entry:
        raise ValueError(f"Talk {tid} plays whole: give its audio, not sections")
    audio_url, path = mp3(entry["audio"])
    rows["talks"].append({
        "id": tid, "title": required_text(entry.get("title"), "talk title"),
        "author": required_text(entry.get("author") or default_author, f"author for {tid}"), "duration": duration(path),
        "audio_url": audio_url, "cover_asset": cover(entry.get("cover")),
        "source": choice(entry.get("source", default_source), SOURCES, "source"),
    })
    return tid
