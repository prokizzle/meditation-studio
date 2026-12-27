"""The one place that talks to ElevenLabs.

Everything else calls `transcribe` and `synthesize`; tests pass a fake `client`.
The elevenlabs SDK is imported lazily so importing this module stays cheap.
"""

import os
from pathlib import Path

REQUEST_TIMEOUT_SECONDS = 120
API_KEY_ENV = "ELEVENLABS_API_KEY"
TTS_MODEL_ID = "eleven_multilingual_v2"
STT_MODEL_ID = "scribe_v2"

# Calm delivery for meditation.
DEFAULT_VOICE_SETTINGS = {
    "stability": 0.7,
    "similarity_boost": 0.8,
    "style": 0.3,
    "use_speaker_boost": True,
}

_REQUEST_OPTIONS = {"timeout_in_seconds": REQUEST_TIMEOUT_SECONDS}


class ProviderError(Exception):
    """A provider call cannot start or failed. The message says what to do."""


def elevenlabs_client():
    api_key = os.environ.get(API_KEY_ENV)
    if not api_key:
        raise ProviderError(
            f"{API_KEY_ENV} is not set. Export your ElevenLabs API key in the "
            f"environment that starts this tool, for example: export {API_KEY_ENV}=..."
        )
    from elevenlabs import ElevenLabs

    return ElevenLabs(api_key=api_key, timeout=REQUEST_TIMEOUT_SECONDS)


def transcribe(audio, *, client=None):
    """Transcribe an audio file into sentence segments with integer millisecond times."""
    from meditation_studio.transcribe import build_segments

    audio = Path(audio)
    if not audio.is_file():
        raise ProviderError(f"Audio file not found: {audio}")
    client = client or elevenlabs_client()
    try:
        with audio.open("rb") as handle:
            result = client.speech_to_text.convert(
                file=handle,
                model_id=STT_MODEL_ID,
                timestamps_granularity="word",
                request_options=_REQUEST_OPTIONS,
            )
    except ProviderError:
        raise
    except Exception as exc:
        raise ProviderError(f"Transcription failed for {audio}: {exc}") from exc
    if result.words is None:
        # None means a malformed response; scribe_v2 reports silence as an empty list.
        raise ProviderError(f"No words returned for {audio}.")
    return build_segments(result.words)


def resolve_voice_id(client, voice_name):
    try:
        voices = client.voices.get_all().voices
    except Exception as exc:
        raise ProviderError(f"Voice lookup failed: {exc}") from exc
    for voice in voices:
        if voice.name.lower() == voice_name.lower():
            return voice.voice_id
    available = ", ".join(sorted(voice.name for voice in voices)) or "none"
    raise ProviderError(
        f"No voice named '{voice_name}' in this ElevenLabs account. Available voices: {available}."
    )


def synthesize(text, voice, out, *, settings=None, client=None):
    """Speak `text` in the named voice and write it to `out`. Returns `out`.

    The voice is checked before any audio is generated, and `out` is replaced
    only after the whole clip arrives, so a failure leaves an existing file intact.
    """
    from elevenlabs import VoiceSettings

    if not text or not text.strip():
        raise ProviderError("Text to synthesize is empty.")
    out = Path(out)
    client = client or elevenlabs_client()
    voice_id = resolve_voice_id(client, voice)
    voice_settings = VoiceSettings(**{**DEFAULT_VOICE_SETTINGS, **(settings or {})})

    partial = out.with_name(out.name + ".partial")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        audio = client.text_to_speech.convert(
            text=text,
            voice_id=voice_id,
            model_id=TTS_MODEL_ID,
            voice_settings=voice_settings,
            request_options=_REQUEST_OPTIONS,
        )
        with partial.open("wb") as handle:
            for chunk in audio:
                handle.write(chunk)
        os.replace(partial, out)
    except Exception as exc:
        partial.unlink(missing_ok=True)
        raise ProviderError(f"Speech synthesis failed for voice '{voice}': {exc}") from exc
    return out
