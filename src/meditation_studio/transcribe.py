#!/usr/bin/env python3
"""Transcribe audio using ElevenLabs Scribe v2 and output timestamped segments."""

import argparse
import json
import sys
from pathlib import Path

from meditation_studio import providers


def build_segments(words):
    """Aggregate word-level timestamps into sentence-level segments.

    A new segment starts when:
    - Gap between consecutive words exceeds 1000ms
    - Previous word ended with sentence-ending punctuation (. ? !)
    """
    segments = []
    current_words = []
    current_start = None
    current_end = None

    for word in words:
        if word.type == "spacing":
            continue

        word_start = round(word.start * 1000)
        word_end = round(word.end * 1000)
        word_text = word.text

        # Determine if we need to start a new segment
        if current_words:
            gap = word_start - current_end if current_end is not None else 0
            prev_text = current_words[-1]
            ends_with_punctuation = prev_text.rstrip().endswith((".", "?", "!"))

            if gap > 1000 or ends_with_punctuation:
                # Flush current segment
                segments.append({
                    "startMs": current_start,
                    "endMs": current_end,
                    "text": " ".join(current_words).strip(),
                })
                current_words = []
                current_start = None
                current_end = None

        if current_start is None:
            current_start = word_start
        current_end = word_end
        current_words.append(word_text)

    # Flush remaining words
    if current_words:
        segments.append({
            "startMs": current_start,
            "endMs": current_end,
            "text": " ".join(current_words).strip(),
        })

    return segments


def main():
    parser = argparse.ArgumentParser(
        description="Transcribe audio using ElevenLabs Scribe v2."
    )
    parser.add_argument("audio_file", help="Path to the audio file to transcribe")
    parser.add_argument(
        "--output", "-o", help="Output file path (default: print to stdout)"
    )
    args = parser.parse_args()

    try:
        segments = providers.transcribe(Path(args.audio_file))
    except providers.ProviderError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    output_json = json.dumps(segments, indent=2)

    if args.output:
        with open(args.output, "w") as f:
            f.write(output_json + "\n")
        print(f"Transcript written to {args.output}", file=sys.stderr)
    else:
        print(output_json)


if __name__ == "__main__":
    main()
