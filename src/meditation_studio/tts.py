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
import os
import sys

from elevenlabs import ElevenLabs, VoiceSettings


# Default voice settings for calm meditation delivery
DEFAULT_SETTINGS = VoiceSettings(
    stability=0.7,
    similarity_boost=0.8,
    style=0.3,
    use_speaker_boost=True,
)

MODEL_ID = "eleven_multilingual_v2"


def get_client() -> ElevenLabs:
    api_key = os.environ.get("ELEVENLABS_API_KEY")
    if not api_key:
        print("Error: ELEVENLABS_API_KEY not set", file=sys.stderr)
        sys.exit(1)
    return ElevenLabs(api_key=api_key)


def resolve_voice_id(client: ElevenLabs, voice_name: str) -> str:
    """Resolve a voice name to its ElevenLabs voice ID."""
    voices = client.voices.get_all()
    for voice in voices.voices:
        if voice.name.lower() == voice_name.lower():
            return voice.voice_id
    print(f"Error: Voice '{voice_name}' not found", file=sys.stderr)
    print("Available voices:", file=sys.stderr)
    for voice in voices.voices:
        cat = voice.category or "unknown"
        print(f"  {voice.name} [{cat}]", file=sys.stderr)
    sys.exit(1)


def generate_speech(
    client: ElevenLabs,
    text: str,
    voice_id: str,
    output_path: str,
    settings: VoiceSettings = DEFAULT_SETTINGS,
) -> str:
    """Generate speech and save to file. Returns output path."""
    audio = client.text_to_speech.convert(
        text=text,
        voice_id=voice_id,
        model_id=MODEL_ID,
        voice_settings=settings,
    )

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path + ".partial", "wb") as f:
        for chunk in audio:
            f.write(chunk)

    os.replace(output_path + ".partial", output_path)
    return output_path


def single_mode(client: ElevenLabs, voice_id: str, text: str, output: str, settings=DEFAULT_SETTINGS):
    """Generate a single audio file from text."""
    path = generate_speech(client, text, voice_id, output, settings)
    print(f"Generated: {path}", file=sys.stderr)


def batch_mode(client: ElevenLabs, voice_id: str, sections_path: str, output_dir: str, settings=DEFAULT_SETTINGS):
    """Generate audio for each section in a JSON file."""
    with open(sections_path) as f:
        sections = json.load(f)

    if not isinstance(sections, list) or not sections or any(
        not isinstance(s, dict) or not isinstance(s.get("text"), str) or not s["text"].strip()
        for s in sections
    ):
        raise ValueError("Sections must be a nonempty array of objects with text")

    os.makedirs(output_dir, exist_ok=True)

    for i, section in enumerate(sections):
        num = f"{i + 1:03d}"
        output_path = os.path.join(output_dir, f"{num}.mp3")
        name = section.get("name", f"Section {i + 1}")
        text = section["text"]

        print(f"  [{num}] {name}...", file=sys.stderr, end=" ", flush=True)
        generate_speech(client, text, voice_id, output_path, settings)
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

    client = get_client()
    voice_id = resolve_voice_id(client, args.voice)

    settings = VoiceSettings(
        stability=args.stability,
        similarity_boost=args.similarity,
        style=args.style,
        use_speaker_boost=True,
    )

    if args.text is not None:
        single_mode(client, voice_id, args.text, args.output, settings)
    else:
        batch_mode(client, voice_id, args.sections, args.output, settings)


if __name__ == "__main__":
    main()
