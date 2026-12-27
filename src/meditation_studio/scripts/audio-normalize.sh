#!/usr/bin/env bash
# Usage: audio-normalize.sh <input-file> <output-file>
# Two-pass EBU R128 loudness normalization via ffmpeg loudnorm.
# Target: -16 LUFS (podcast/meditation standard).
set -euo pipefail

if [ $# -ne 2 ]; then
  echo "Usage: audio-normalize.sh <input-file> <output-file>" >&2
  exit 1
fi

INPUT="$1"
OUTPUT="$2"

if [ ! -f "$INPUT" ]; then
  echo "Error: File not found: $INPUT" >&2
  exit 1
fi

# Pass 1: Measure loudness — capture JSON block from ffmpeg output
LOUDNESS_JSON=$(ffmpeg -i "$INPUT" -af loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json -f null - 2>&1 \
  | python3 -c "
import sys, json, re
text = sys.stdin.read()
match = re.search(r'\{[^}]+\}', text, re.DOTALL)
if not match:
    print('ERROR: No loudnorm JSON found', file=sys.stderr)
    sys.exit(1)
d = json.loads(match.group())
print(f\"{d['input_i']} {d['input_tp']} {d['input_lra']} {d['input_thresh']}\")
")

read INPUT_I INPUT_TP INPUT_LRA INPUT_THRESH <<< "$LOUDNESS_JSON"

# Pass 2: Apply normalization with measured values
ffmpeg -y -i "$INPUT" \
  -af "loudnorm=I=-16:TP=-1.5:LRA=11:measured_I=${INPUT_I}:measured_TP=${INPUT_TP}:measured_LRA=${INPUT_LRA}:measured_thresh=${INPUT_THRESH}:linear=true" \
  -codec:a libmp3lame -b:a 192k -ar 44100 -ac 1 \
  "$OUTPUT" 2>/dev/null

echo "$OUTPUT"
