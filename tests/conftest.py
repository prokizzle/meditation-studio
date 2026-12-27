"""Shared test fakes. Tests never touch the network."""
from types import SimpleNamespace

import pytest


class FakeClient:
    """Stands in for elevenlabs.ElevenLabs.

    voices:       names of voices the fake account has.
    fail_on_call: raise RuntimeError on the Nth synthesize call (1-based).
    calls:        number of synthesize calls made so far (failed ones included).
    words:        word objects (seconds) returned by speech-to-text.
    """

    def __init__(self, voices=("Aria",), fail_on_call=None, words=None, audio=(b"audio",)):
        self._voices = [
            SimpleNamespace(name=name, voice_id=f"id-{i}", category="premade")
            for i, name in enumerate(voices)
        ]
        self.fail_on_call = fail_on_call
        self.calls = 0
        self.last_kwargs = None
        self.words = words
        self._audio = audio
        self.voices = SimpleNamespace(get_all=lambda: SimpleNamespace(voices=self._voices))
        self.text_to_speech = SimpleNamespace(convert=self._convert)
        self.speech_to_text = SimpleNamespace(convert=self._transcribe)

    def _convert(self, **kwargs):
        self.calls += 1
        self.last_kwargs = kwargs
        if self.fail_on_call is not None and self.calls == self.fail_on_call:
            raise RuntimeError("fake network error")
        return iter(self._audio)

    def _transcribe(self, **kwargs):
        self.last_kwargs = kwargs
        return SimpleNamespace(words=self.words)


@pytest.fixture
def fake_client():
    return FakeClient()
