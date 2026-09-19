#!/usr/bin/env python3
"""Run Silero VAD on an audio file and output a JSON voice activity map."""

import argparse
import json
import sys

import torch
import torchaudio


def main():
    parser = argparse.ArgumentParser(
        description="Run Silero VAD on an audio file and output a JSON voice activity map."
    )
    parser.add_argument("audio_file", help="Path to the audio file to analyze")
    parser.add_argument(
        "--output", "-o",
        help="Path to write JSON output (default: stdout)",
        default=None,
    )
    args = parser.parse_args()

    # Load audio
    waveform, sample_rate = torchaudio.load(args.audio_file)

    # Convert to mono if needed
    if waveform.shape[0] > 1:
        waveform = waveform.mean(dim=0, keepdim=True)

    # Resample to 16kHz if needed
    if sample_rate != 16000:
        resampler = torchaudio.transforms.Resample(
            orig_freq=sample_rate, new_freq=16000
        )
        waveform = resampler(waveform)
        sample_rate = 16000

    # Load Silero VAD model. Pinned to a reviewed commit on the upstream default branch
    # (owner/repo:ref form) rather than "snakers4/silero-vad" (implicit HEAD), which would
    # execute whatever the mutable GitHub repo currently contains. trust_repo=True is kept
    # only because torch.hub still requires it even for a full-SHA ref.
    #
    # To update the pin: review the diff at
    # https://github.com/snakers4/silero-vad/compare/<SILERO_VAD_COMMIT>...master, then get
    # the new commit with:
    #   gh api repos/snakers4/silero-vad/commits/master --jq .sha
    SILERO_VAD_COMMIT = "60b7ffa243625ebdc1070275a29f18c87843786a"
    EXPECTED_UTILS_COUNT = 5  # get_speech_timestamps, save_audio, read_audio, VADIterator, collect_chunks
    loaded = torch.hub.load(
        f"snakers4/silero-vad:{SILERO_VAD_COMMIT}", "silero_vad", trust_repo=True
    )
    # torch.hub.load's return shape is not part of any typed contract, so this pinned
    # commit's actual (model, utils) structure is validated before it is unpacked and
    # indexed, rather than trusted, and any mismatch names the pin so it's clear which
    # commit needs re-review rather than looking like an unrelated crash.
    if not isinstance(loaded, (tuple, list)) or len(loaded) != 2:
        print(
            f"Error: snakers4/silero-vad:{SILERO_VAD_COMMIT} did not return "
            f"(model, utils); got: {loaded!r}",
            file=sys.stderr,
        )
        sys.exit(1)
    model, utils = loaded
    if not isinstance(utils, (tuple, list)) or len(utils) != EXPECTED_UTILS_COUNT:
        print(
            f"Error: snakers4/silero-vad:{SILERO_VAD_COMMIT} returned "
            f"{len(utils) if isinstance(utils, (tuple, list)) else 'a non-sequence'} "
            f"util(s), expected {EXPECTED_UTILS_COUNT}.",
            file=sys.stderr,
        )
        sys.exit(1)
    get_speech_timestamps = utils[0]
    if not callable(get_speech_timestamps):
        print(
            f"Error: snakers4/silero-vad:{SILERO_VAD_COMMIT} utils[0] "
            "(get_speech_timestamps) is not callable.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Run VAD
    speech_timestamps = get_speech_timestamps(
        waveform.squeeze(),
        model,
        threshold=0.5,
        min_speech_duration_ms=250,
        min_silence_duration_ms=300,
        sampling_rate=sample_rate,
    )

    # Total duration in milliseconds
    total_samples = waveform.shape[1]
    total_ms = int(total_samples / sample_rate * 1000)

    # Build full segment map (speech + silence)
    segments = []
    cursor_ms = 0

    for ts in speech_timestamps:
        start_ms = int(ts["start"] / sample_rate * 1000)
        end_ms = int(ts["end"] / sample_rate * 1000)

        # Add silence segment before this speech if there's a gap
        if start_ms > cursor_ms:
            segments.append(
                {
                    "startMs": cursor_ms,
                    "endMs": start_ms,
                    "isSpeech": False,
                    "durationMs": start_ms - cursor_ms,
                }
            )

        # Add speech segment
        segments.append(
            {
                "startMs": start_ms,
                "endMs": end_ms,
                "isSpeech": True,
                "durationMs": end_ms - start_ms,
            }
        )
        cursor_ms = end_ms

    # Add trailing silence if needed
    if cursor_ms < total_ms:
        segments.append(
            {
                "startMs": cursor_ms,
                "endMs": total_ms,
                "isSpeech": False,
                "durationMs": total_ms - cursor_ms,
            }
        )

    result = {"segments": segments}
    json_output = json.dumps(result, indent=2)

    if args.output:
        with open(args.output, "w") as f:
            f.write(json_output)
            f.write("\n")
        print(f"VAD output written to {args.output}", file=sys.stderr)
    else:
        print(json_output)


if __name__ == "__main__":
    main()
