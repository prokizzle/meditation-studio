#!/usr/bin/env python3
"""Run Silero VAD on an audio file and output a JSON voice activity map.

Audio is decoded, downmixed to mono and resampled to 16 kHz by the system `ffmpeg`
(a README prerequisite). The model comes from the `silero-vad` PyPI package, pinned in
pyproject.toml and locked in uv.lock, installed without extras, so nothing is fetched or executed from
GitHub at run time and neither torchaudio nor TorchCodec is needed.
"""

import argparse
import json
import subprocess
import sys

import torch
from silero_vad import get_speech_timestamps, load_silero_vad

SAMPLE_RATE = 16000
VAD_THRESHOLD = 0.5
MIN_SPEECH_DURATION_MS = 250
MIN_SILENCE_DURATION_MS = 300
FLOAT32_BYTES = 4
FFMPEG_INSTALL_HINT = (
    "ffmpeg was not found on PATH. Install it (macOS: `brew install ffmpeg`; "
    "Debian/Ubuntu: `apt install ffmpeg`) and re-run, or run the process-meditation "
    "skill with --skip-vad."
)


class AudioDecodeError(Exception):
    """The input could not be turned into 16 kHz mono float samples."""


def decode_audio(path, sample_rate=SAMPLE_RATE):
    """Decode any ffmpeg-readable file to a 1-D float32 tensor at `sample_rate`, mono."""
    # "file:" keeps ffmpeg from reading a `name:` prefix (`Day 1: Breath.mp3`) as a protocol.
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-i", "file:" + path,
        "-ac", "1", "-ar", str(sample_rate),
        "-f", "f32le", "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False)
    except FileNotFoundError as exc:
        raise AudioDecodeError(FFMPEG_INSTALL_HINT) from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise AudioDecodeError(
            f"ffmpeg could not decode {path} (exit {proc.returncode}): {stderr or 'no error output'}"
        )
    if not proc.stdout:
        raise AudioDecodeError(f"ffmpeg decoded no audio samples from {path}")
    if len(proc.stdout) % FLOAT32_BYTES:
        raise AudioDecodeError(f"ffmpeg returned a truncated float32 stream for {path}")
    # bytearray: torch.frombuffer needs a writable buffer to avoid a warning.
    return torch.frombuffer(bytearray(proc.stdout), dtype=torch.float32)


def samples_to_ms(samples, sample_rate=SAMPLE_RATE):
    return int(samples / sample_rate * 1000)


def build_segment_map(speech_timestamps, total_samples, sample_rate=SAMPLE_RATE):
    """Return contiguous speech and silence segments covering the whole recording."""
    total_ms = samples_to_ms(total_samples, sample_rate)
    segments = []
    cursor_ms = 0
    for ts in speech_timestamps:
        start_ms = samples_to_ms(ts["start"], sample_rate)
        end_ms = samples_to_ms(ts["end"], sample_rate)
        if start_ms > cursor_ms:
            segments.append(_segment(cursor_ms, start_ms, is_speech=False))
        segments.append(_segment(start_ms, end_ms, is_speech=True))
        cursor_ms = end_ms
    if cursor_ms < total_ms:
        segments.append(_segment(cursor_ms, total_ms, is_speech=False))
    return segments


def _segment(start_ms, end_ms, is_speech):
    return {
        "startMs": start_ms,
        "endMs": end_ms,
        "isSpeech": is_speech,
        "durationMs": end_ms - start_ms,
    }


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run Silero VAD on an audio file and output a JSON voice activity map."
    )
    parser.add_argument("audio_file", help="Path to the audio file to analyze")
    parser.add_argument(
        "--output", "-o",
        help="Path to write JSON output (default: stdout)",
        default=None,
    )
    return parser.parse_args()


def main():
    args = parse_args()

    try:
        waveform = decode_audio(args.audio_file)
    except AudioDecodeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    model = load_silero_vad()
    speech_timestamps = get_speech_timestamps(
        waveform,
        model,
        threshold=VAD_THRESHOLD,
        min_speech_duration_ms=MIN_SPEECH_DURATION_MS,
        min_silence_duration_ms=MIN_SILENCE_DURATION_MS,
        sampling_rate=SAMPLE_RATE,
    )

    segments = build_segment_map(speech_timestamps, waveform.shape[0])
    json_output = json.dumps({"segments": segments}, indent=2)

    if args.output:
        with open(args.output, "w") as f:
            f.write(json_output)
            f.write("\n")
        print(f"VAD output written to {args.output}", file=sys.stderr)
    else:
        print(json_output)


if __name__ == "__main__":
    main()
