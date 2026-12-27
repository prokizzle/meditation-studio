from types import SimpleNamespace

import pytest

from conftest import FakeClient
from meditation_studio.providers import (
    REQUEST_TIMEOUT_SECONDS,
    ProviderError,
    elevenlabs_client,
    synthesize,
    transcribe,
)


def word(text, start, end, kind="word"):
    return SimpleNamespace(type=kind, text=text, start=start, end=end)


def test_missing_key_message(monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="ELEVENLABS_API_KEY"):
        elevenlabs_client()


def test_client_has_120s_timeout(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "fake-key")
    client = elevenlabs_client()
    assert REQUEST_TIMEOUT_SECONDS == 120
    assert client._client_wrapper.get_timeout() == 120


def test_unknown_voice(tmp_path):
    fake = FakeClient(voices=["Aria"])
    with pytest.raises(ProviderError, match="No voice named 'Nobody'"):
        synthesize("Hello.", "Nobody", tmp_path / "a.mp3", client=fake)
    assert not (tmp_path / "a.mp3").exists()
    assert fake.calls == 0


def test_voice_lookup_failure_is_provider_error(tmp_path):
    fake = FakeClient(voices=["Aria"])

    def boom():
        raise RuntimeError("401 bad key")

    fake.voices = SimpleNamespace(get_all=boom)
    with pytest.raises(ProviderError, match="Voice lookup failed: 401 bad key"):
        synthesize("Hello.", "Aria", tmp_path / "a.mp3", client=fake)
    assert not (tmp_path / "a.mp3").exists()
    assert fake.calls == 0


def test_unknown_voice_lists_available(tmp_path):
    fake = FakeClient(voices=["Aria", "Bob"])
    with pytest.raises(ProviderError, match="Aria.*Bob"):
        synthesize("Hello.", "Nobody", tmp_path / "a.mp3", client=fake)


def test_synthesize_writes_file_with_timeout_and_settings(tmp_path):
    fake = FakeClient(voices=["Aria"], audio=(b"ab", b"cd"))
    out = synthesize("Hello.", "aria", tmp_path / "sub" / "a.mp3", settings={"stability": 0.2}, client=fake)
    assert out == tmp_path / "sub" / "a.mp3"
    assert out.read_bytes() == b"abcd"
    assert not (tmp_path / "sub" / "a.mp3.partial").exists()
    assert fake.calls == 1
    assert fake.last_kwargs["voice_id"] == "id-0"
    assert fake.last_kwargs["voice_settings"].stability == 0.2
    assert fake.last_kwargs["request_options"] == {"timeout_in_seconds": 120}


def test_synthesize_failure_keeps_existing_file(tmp_path):
    out = tmp_path / "a.mp3"
    out.write_bytes(b"old")
    fake = FakeClient(voices=["Aria"], fail_on_call=1)
    with pytest.raises(ProviderError, match="fake network error"):
        synthesize("Hello.", "Aria", out, client=fake)
    assert out.read_bytes() == b"old"
    assert not (tmp_path / "a.mp3.partial").exists()


def test_synthesize_rejects_empty_text(tmp_path):
    with pytest.raises(ProviderError, match="empty"):
        synthesize("  ", "Aria", tmp_path / "a.mp3", client=FakeClient())


def test_transcribe_returns_ms_segments(tmp_path):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")
    fake = FakeClient(words=[
        word("All", 0.1, 0.3), word(" ", 0.3, 0.4, "spacing"),
        word("right.", 0.4, 0.8), word("Notice", 1.0, 1.3),
    ])
    segments = transcribe(audio, client=fake)
    assert segments == [
        {"startMs": 100, "endMs": 800, "text": "All right."},
        {"startMs": 1000, "endMs": 1300, "text": "Notice"},
    ]
    assert all(isinstance(s["startMs"], int) and isinstance(s["endMs"], int) for s in segments)
    assert fake.last_kwargs["request_options"] == {"timeout_in_seconds": 120}


def test_transcribe_none_words_is_error(tmp_path):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")
    with pytest.raises(ProviderError, match="No words"):
        transcribe(audio, client=FakeClient(words=None))


def test_transcribe_missing_file(tmp_path):
    with pytest.raises(ProviderError, match="not found"):
        transcribe(tmp_path / "nope.mp3", client=FakeClient())


def test_fake_client_fail_on_call_counts():
    fake = FakeClient(voices=["Aria"], fail_on_call=2)
    fake.text_to_speech.convert(text="a")
    with pytest.raises(RuntimeError):
        fake.text_to_speech.convert(text="b")
    assert fake.calls == 2
