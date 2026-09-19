#!/usr/bin/env bash
# Usage: audio-convert.sh <input-file> <output.mp3>
# Converts any audio format to MP3 (192k CBR, mono, 44.1kHz).
set -euo pipefail

if [ $# -ne 2 ]; then
  echo "Usage: audio-convert.sh <input-file> <output.mp3>" >&2
  exit 1
fi

INPUT="$1"
OUTPUT="$2"

if [ ! -f "$INPUT" ]; then
  echo "Error: File not found: $INPUT" >&2
  exit 1
fi

ffmpeg -y -i "$INPUT" -codec:a libmp3lame -b:a 192k -ar 44100 -ac 1 "$OUTPUT" 2>/dev/null

echo "$OUTPUT"
