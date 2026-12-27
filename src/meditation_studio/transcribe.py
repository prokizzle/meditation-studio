#!/usr/bin/env python3
"""Transcribe audio using ElevenLabs Scribe v2 and output timestamped segments."""

import argparse
import json
import os
import sys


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

    api_key = os.environ.get("ELEVENLABS_API_KEY")
    if not api_key:
        print("Error: ELEVENLABS_API_KEY environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    audio_path = args.audio_file
    if not os.path.isfile(audio_path):
        print(f"Error: Audio file not found: {audio_path}", file=sys.stderr)
        sys.exit(1)

    from elevenlabs import ElevenLabs

    client = ElevenLabs(api_key=api_key)

    with open(audio_path, "rb") as f:
        result = client.speech_to_text.convert(
            file=f,
            model_id="scribe_v2",
            timestamps_granularity="word",
        )

    if result.words is None:
        # A None words list means the API returned no timing data at all (an
        # unexpected/malformed response), not merely "no speech detected" —
        # scribe_v2 represents silence as an empty list, not None. Surfacing
        # this distinctly rather than treating it as zero segments keeps a
        # broken transcription from silently masquerading as an empty but
        # valid one downstream.
        print(f"Error: No words returned for {audio_path}.", file=sys.stderr)
        sys.exit(1)

    segments = build_segments(result.words)
    output_json = json.dumps(segments, indent=2)

    if args.output:
        with open(args.output, "w") as f:
            f.write(output_json + "\n")
        print(f"Transcript written to {args.output}", file=sys.stderr)
    else:
        print(output_json)


if __name__ == "__main__":
    main()
