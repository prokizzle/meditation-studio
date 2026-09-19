#!/usr/bin/env bash
# Usage: audio-split.sh <input-file> <segments-json> <output-dir>
set -euo pipefail
if [ $# -ne 3 ]; then
  echo "Usage: audio-split.sh <input-file> <segments-json> <output-dir>" >&2
  exit 1
fi
python3 - "$1" "$2" "$3" <<'PYTHON'
import json, math, pathlib, subprocess, sys
source, manifest, output = map(pathlib.Path, sys.argv[1:])
if not source.is_file():
    raise ValueError(f"Missing audio: {source}")
segments = json.loads(manifest.read_text())
if not isinstance(segments, list) or not segments:
    raise ValueError("Expected nonempty segments array")
# Probe the source once so a segment can never be requested past its end.
duration_seconds = float(subprocess.check_output([
    "ffprobe", "-v", "error", "-show_entries", "format=duration",
    "-of", "csv=p=0", str(source),
], text=True))
if not math.isfinite(duration_seconds) or duration_seconds <= 0:
    raise ValueError(f"Invalid audio duration: {source}")
duration_ms = duration_seconds * 1000
# ffprobe can under-report the final MP3 frame by a fraction of a millisecond.
duration_limit_ms = duration_ms + 1
for seg in segments:
    start, end = seg["startMs"], seg["endMs"]
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (start, end)) or not 0 <= start < end <= duration_limit_ms:
        raise ValueError(
            f"Segment bounds must satisfy 0 <= startMs < endMs <= durationMs ({duration_ms:.0f}); got {seg}")
output.mkdir(parents=True, exist_ok=True)
for i, seg in enumerate(segments, 1):
    target = output / f"{i:03d}.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(source),
        "-ss", str(seg["startMs"] / 1000), "-to", str(seg["endMs"] / 1000),
        "-codec:a", "libmp3lame", "-b:a", "192k", "-ar", "44100", "-ac", "1", str(target)], check=True)
    print(target)
PYTHON
