#!/usr/bin/env python3
"""ElevenLabs Text-to-Speech for meditation content.

Single mode:
  tts.py --voice "<voice name>" --text "Welcome." -o output.mp3

Batch mode:
  tts.py --voice "<voice name>" --sections sections.json -o output/chunks/

sections.json format:
  [{"name": "Welcome & Settling", "text": "Welcome to today's meditation..."}]

Requires ELEVENLABS_API_KEY environment variable.
"""

import argparse
import json
import sys
from pathlib import Path

from meditation_studio import providers
from meditation_studio.providers import DEFAULT_VOICE_SETTINGS, ProviderError


def single_mode(client, voice: str, text: str, output: str, settings=None):
    """Generate a single audio file from text."""
    path = providers.synthesize(text, voice, Path(output), settings=settings, client=client)
    print(f"Generated: {path}", file=sys.stderr)


def batch_mode(client, voice: str, sections_path: str, output_dir: str, settings=None):
    """Generate audio for each section in a JSON file."""
    with open(sections_path) as f:
        sections = json.load(f)

    if not isinstance(sections, list) or not sections or any(
        not isinstance(s, dict) or not isinstance(s.get("text"), str) or not s["text"].strip()
        for s in sections
    ):
        raise ValueError("Sections must be a nonempty array of objects with text")

    Path(output_dir).mkdir(parents=True, exist_ok=True)

    for i, section in enumerate(sections):
        num = f"{i + 1:03d}"
        output_path = Path(output_dir) / f"{num}.mp3"
        name = section.get("name", f"Section {i + 1}")
        text = section["text"]

        print(f"  [{num}] {name}...", file=sys.stderr, end=" ", flush=True)
        providers.synthesize(text, voice, output_path, settings=settings, client=client)
        print("done", file=sys.stderr)

    print(f"Generated {len(sections)} sections in {output_dir}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="ElevenLabs TTS for meditation content")
    parser.add_argument("--voice", required=True, help="Name of a voice in the connected ElevenLabs account")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--text", help="Text to speak (single mode)")
    mode.add_argument("--sections", help="Path to sections JSON (batch mode)")
    parser.add_argument("-o", "--output", required=True, help="Output file or directory")
    parser.add_argument("--stability", type=float, default=0.7)
    parser.add_argument("--similarity", type=float, default=0.8)
    parser.add_argument("--style", type=float, default=0.3)
    args = parser.parse_args()

    if any(not 0 <= value <= 1 for value in (args.stability, args.similarity, args.style)):
        parser.error("Voice settings must be between 0 and 1")

    if args.text is not None and not args.text.strip():
        parser.error("--text must not be empty")

    settings = {
        **DEFAULT_VOICE_SETTINGS,
        "stability": args.stability,
        "similarity_boost": args.similarity,
        "style": args.style,
    }

    try:
        client = providers.elevenlabs_client()
        if args.text is not None:
            single_mode(client, args.voice, args.text, args.output, settings)
        else:
            batch_mode(client, args.voice, args.sections, args.output, settings)
    except ProviderError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
