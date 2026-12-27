"""The operations the MCP tools run: process a recording, voice a script, cut audio, build a course.

Each function does one whole step and returns plain data. Long ones take a `progress(fraction,
message)` callback. Functions that reach ElevenLabs take an optional `client`, passed through to
the providers, so tests run with a fake and never touch the network.
"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from meditation_studio import catalog, providers

SCRIPTS_DIR = Path(__file__).parent / "scripts"
DEFAULT_SECTION_COUNT = 3
NORMALIZE_SUFFIX = ".norm.mp3"
# ffprobe can under-report the last MP3 frame by a fraction of a millisecond (as audio-split.sh allows).
DURATION_TOLERANCE_MS = 1

FFMPEG_MISSING = "ffmpeg and ffprobe must be on PATH: install them with your package manager"


def noop(fraction, message):
    """Default progress callback: ignore."""


def require_ffmpeg():
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        raise RuntimeError(FFMPEG_MISSING)


# --- process_recording -------------------------------------------------------------------------

def _speech_map(audio):
    """Speech and silence segments for a recording, from Silero VAD. Imports torch only when run."""
    from silero_vad import get_speech_timestamps, load_silero_vad

    from meditation_studio import vad

    waveform = vad.decode_audio(str(audio))
    timestamps = get_speech_timestamps(
        waveform,
        load_silero_vad(),
        threshold=vad.VAD_THRESHOLD,
        min_speech_duration_ms=vad.MIN_SPEECH_DURATION_MS,
        min_silence_duration_ms=vad.MIN_SILENCE_DURATION_MS,
        sampling_rate=vad.SAMPLE_RATE,
    )
    return vad.build_segment_map(timestamps, waveform.shape[0])


def _probe_duration_ms(audio):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(audio)],
        capture_output=True, text=True, check=True,
    ).stdout
    return round(float(out) * 1000)


def _write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def _best_silence(gap_start, gap_end, silences):
    """The longest stretch of VAD silence inside a gap, as (start, end); the gap itself without VAD."""
    if silences is None:
        return gap_start, gap_end
    overlaps = [(max(s, gap_start), min(e, gap_end)) for s, e in silences]
    overlaps = [(s, e) for s, e in overlaps if e > s]
    return max(overlaps, key=lambda pair: pair[1] - pair[0], default=(gap_start, gap_end))


def _boundaries(segments, silences, section_count):
    """(index of the segment a section ends on, split time) for the longest silences, in order."""
    candidates = []
    for i in range(len(segments) - 1):
        start, end = _best_silence(segments[i]["endMs"], segments[i + 1]["startMs"], silences)
        candidates.append((end - start, i, (start + end) // 2))
    # Longest first; the earliest wins a tie.
    longest = sorted(candidates, key=lambda c: (-c[0], c[1]))[: section_count - 1]
    return sorted((i, at) for _, i, at in longest)


def _draft_sections(segments, boundaries, duration_ms):
    sections, first, start = [], 0, 0
    for number, (last, at) in enumerate(boundaries + [(len(segments) - 1, duration_ms)], 1):
        text = " ".join(seg["text"] for seg in segments[first : last + 1])
        sections.append({"name": f"Section {number}", "startMs": start, "endMs": at, "transcript": text})
        first, start = last + 1, at
    return sections


def process_recording(audio, out_dir, *, skip_vad=False, progress=noop, client=None,
                      section_count=DEFAULT_SECTION_COUNT):
    """Transcribe a recording, map its speech and silence, and draft sections.

    Writes transcript.json (and vad.json unless `skip_vad`) to `out_dir`. Draft boundaries fall in
    the middle of the `section_count - 1` longest silences between transcript segments. Returns
    {"sections": [{name, startMs, endMs, transcript}], "durationMs": int}.
    """
    require_ffmpeg()
    audio, out_dir = Path(audio), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    progress(0.05, "Transcribing")
    segments = providers.transcribe(audio, client=client)
    if not segments:
        raise ValueError(f"No speech was found in {audio}; there is nothing to divide into sections.")
    _write_json(out_dir / "transcript.json", {"segments": segments})

    silences, duration_ms = None, None
    if skip_vad:
        duration_ms = _probe_duration_ms(audio)
    else:
        progress(0.6, "Finding silences")
        speech_map = _speech_map(audio)
        _write_json(out_dir / "vad.json", {"segments": speech_map})
        silences = [(s["startMs"], s["endMs"]) for s in speech_map if not s["isSpeech"]]
        duration_ms = speech_map[-1]["endMs"] if speech_map else _probe_duration_ms(audio)

    progress(0.95, "Drafting sections")
    boundaries = _boundaries(segments, silences, max(1, section_count))
    progress(1.0, "Done")
    return {"sections": _draft_sections(segments, boundaries, duration_ms), "durationMs": duration_ms}


# --- voice_script ------------------------------------------------------------------------------

def _clip_name(voice, text):
    return hashlib.sha256(f"{voice}\n{text}".encode()).hexdigest() + ".mp3"


def voice_script(sections, voice, out_dir, *, settings=None, progress=noop, client=None):
    """Speak each section's "text" in `voice`, one mp3 per section named by the hash of voice and text.

    A clip already on disk is skipped, so a run that stopped halfway finishes the rest when run
    again. Returns {"files": [{section, path, skipped}], "generated": int, "skipped": int}.
    """
    out_dir = Path(out_dir)
    for number, section in enumerate(sections, 1):
        text = section.get("text") if isinstance(section, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"Cannot voice section {number}: it has no text.")
    client = client or providers.elevenlabs_client()

    files, total = [], len(sections)
    for number, section in enumerate(sections, 1):
        target = out_dir / _clip_name(voice, section["text"])
        skipped = target.is_file() and target.stat().st_size > 0
        if not skipped:
            providers.synthesize(section["text"], voice, target, settings=settings, client=client)
        files.append({"section": number, "path": str(target), "skipped": skipped})
        progress(number / total, f"Voiced section {number} of {total}")
    skipped_count = sum(f["skipped"] for f in files)
    return {"files": files, "generated": total - skipped_count, "skipped": skipped_count}


# --- edit_audio --------------------------------------------------------------------------------

def _check_segments(segments, duration_ms):
    if not segments:
        raise ValueError("No segments to cut.")
    for number, seg in enumerate(segments, 1):
        start, end = seg.get("startMs"), seg.get("endMs")
        numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (start, end))
        if not numbers or not 0 <= start < end <= duration_ms + DURATION_TOLERANCE_MS:
            raise ValueError(
                f"Cannot cut segment {number}: need 0 <= startMs < endMs <= {duration_ms} ms "
                f"(the recording's length); got {seg}."
            )


def _run_script(name, *args):
    result = subprocess.run(["bash", str(SCRIPTS_DIR / name), *map(str, args)],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"{name} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout


def edit_audio(audio, segments, out_dir, *, normalize=True):
    """Cut `audio` into one mp3 per segment ({startMs, endMs}) and, by default, level each to -16 LUFS.

    Bounds are checked against the file's length before anything is written. Returns the paths in order.
    """
    require_ffmpeg()
    audio, out_dir = Path(audio), Path(out_dir)
    if not audio.is_file():
        raise FileNotFoundError(f"Audio file not found: {audio}")
    _check_segments(segments, _probe_duration_ms(audio))

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        json.dump(segments, handle)
    try:
        printed = _run_script("audio-split.sh", audio, handle.name, out_dir)
    finally:
        os.unlink(handle.name)
    paths = [Path(line) for line in printed.splitlines() if line.strip()]
    if normalize:
        for path in paths:
            leveled = path.with_name(path.stem + NORMALIZE_SUFFIX)
            _run_script("audio-normalize.sh", path, leveled)
            os.replace(leveled, path)
    return paths


# --- build_course ------------------------------------------------------------------------------

def build_course(manifest_path, settings, reviewed_by, write=False):
    """Validate a manifest and merge it into the catalog. A dry run unless `write` is true."""
    return catalog.publish_manifest(settings, manifest_path, reviewed_by, write)
