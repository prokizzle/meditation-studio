#!/usr/bin/env bash
# Usage: audio-duration.sh <audio-file>
# Output: duration in seconds (decimal) to stdout
set -euo pipefail

if [ $# -ne 1 ]; then
  echo "Usage: audio-duration.sh <audio-file>" >&2
  exit 1
fi

FILE="$1"

if [ ! -f "$FILE" ]; then
  echo "Error: File not found: $FILE" >&2
  exit 1
fi

ffprobe -v quiet -show_entries format=duration -of csv=p=0 "$FILE"
