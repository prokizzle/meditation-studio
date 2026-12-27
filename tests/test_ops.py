"""Offline checks for ops.py. Providers are faked; ffmpeg tests skip when it is absent."""
import json
import shutil
import subprocess

import pytest

from conftest import FakeClient
from meditation_studio import ops
from meditation_studio.catalog import CatalogSettings
from meditation_studio.providers import ProviderError

SECTIONS_3 = [{"text": "Settle in."}, {"text": "Follow the breath."}, {"text": "Rest here."}]
needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed"
)


def test_voice_script_resumes(tmp_path):
    fake = FakeClient(voices=["Aria"], fail_on_call=2)
    with pytest.raises(ProviderError):
        ops.voice_script(SECTIONS_3, "Aria", tmp_path, client=fake)
    assert len(list(tmp_path.glob("*.mp3"))) == 1
    fake2 = FakeClient(voices=["Aria"])
    report = ops.voice_script(SECTIONS_3, "Aria", tmp_path, client=fake2)
    assert fake2.calls == 2
    assert len(list(tmp_path.glob("*.mp3"))) == 3
    assert report["generated"] == 2 and report["skipped"] == 1


def test_voice_script_names_files_by_voice_and_text(tmp_path):
    ops.voice_script(SECTIONS_3[:1], "Aria", tmp_path, client=FakeClient(voices=["Aria"]))
    other = tmp_path / "other"
    ops.voice_script(SECTIONS_3[:1], "aria", other, client=FakeClient(voices=["Aria"]))
    assert {p.name for p in tmp_path.glob("*.mp3")} != {p.name for p in other.glob("*.mp3")}


def test_voice_script_unknown_voice_generates_nothing(tmp_path):
    fake = FakeClient(voices=["Aria"])
    with pytest.raises(ProviderError, match="Nova"):
        ops.voice_script(SECTIONS_3, "Nova", tmp_path, client=fake)
    assert fake.calls == 0 and not list(tmp_path.glob("*.mp3"))


def test_voice_script_reports_progress(tmp_path):
    seen = []
    ops.voice_script(SECTIONS_3, "Aria", tmp_path, client=FakeClient(voices=["Aria"]),
                     progress=lambda fraction, message: seen.append(fraction))
    assert seen[-1] == 1.0 and seen == sorted(seen)


def test_voice_script_rejects_section_without_text(tmp_path):
    with pytest.raises(ValueError, match="section 2"):
        ops.voice_script([{"text": "ok"}, {"name": "empty"}], "Aria", tmp_path,
                         client=FakeClient(voices=["Aria"]))


def test_missing_ffmpeg_message(monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RuntimeError, match="ffmpeg and ffprobe"):
        ops.require_ffmpeg()


class Word:
    def __init__(self, text, start, end):
        self.text, self.start, self.end, self.type = text, start, end, "word"


def _words():
    # Sentences end at 10s, 20s, 30s, 40s; gaps: 2s, 9s, 1.5s, 6s? (see expected below)
    spans = [(0, 10), (12, 20), (29, 33), (34.5, 40), (46, 50)]
    return [Word(f"Line{i}.", s, e) for i, (s, e) in enumerate(spans)]


def test_process_recording_drafts_sections(tmp_path, monkeypatch):
    audio = tmp_path / "talk.mp3"
    audio.write_bytes(b"x")
    monkeypatch.setattr(ops, "require_ffmpeg", lambda: None)
    monkeypatch.setattr(ops, "_speech_map", lambda path: [
        {"startMs": 0, "endMs": 10000, "isSpeech": True, "durationMs": 10000},
        {"startMs": 10000, "endMs": 12000, "isSpeech": False, "durationMs": 2000},
        {"startMs": 12000, "endMs": 20000, "isSpeech": True, "durationMs": 8000},
        {"startMs": 20000, "endMs": 29000, "isSpeech": False, "durationMs": 9000},
        {"startMs": 29000, "endMs": 40000, "isSpeech": True, "durationMs": 11000},
        {"startMs": 40000, "endMs": 46000, "isSpeech": False, "durationMs": 6000},
        {"startMs": 46000, "endMs": 51000, "isSpeech": True, "durationMs": 5000},
    ])
    result = ops.process_recording(audio, tmp_path / "out", client=FakeClient(words=_words()))
    sections = result["sections"]
    assert result["durationMs"] == 51000
    assert [s["name"] for s in sections] == ["Section 1", "Section 2", "Section 3"]
    assert sections[0]["startMs"] == 0 and sections[-1]["endMs"] == 51000
    # split at the middle of the 9 s and 6 s silences
    assert sections[0]["endMs"] == sections[1]["startMs"] == 24500
    assert sections[1]["endMs"] == sections[2]["startMs"] == 43000
    assert "Line2." in sections[1]["transcript"] and "Line0." in sections[0]["transcript"]
    assert (tmp_path / "out" / "transcript.json").is_file()
    assert json.loads((tmp_path / "out" / "vad.json").read_text())["segments"]


def test_process_recording_skip_vad_uses_gaps(tmp_path, monkeypatch):
    audio = tmp_path / "talk.mp3"
    audio.write_bytes(b"x")
    monkeypatch.setattr(ops, "require_ffmpeg", lambda: None)
    monkeypatch.setattr(ops, "_probe_duration_ms", lambda path: 51000)
    monkeypatch.setattr(ops, "_speech_map", lambda path: pytest.fail("VAD must not run"))
    result = ops.process_recording(audio, tmp_path / "out", skip_vad=True,
                                   client=FakeClient(words=_words()))
    assert [s["endMs"] for s in result["sections"][:2]] == [24500, 43000]
    assert not (tmp_path / "out" / "vad.json").exists()


def _tone(path, seconds=2):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:duration={seconds}", str(path)], check=True)


@needs_ffmpeg
def test_edit_audio_rejects_out_of_range(tmp_path):
    audio = tmp_path / "tone.mp3"
    _tone(audio)
    with pytest.raises(ValueError, match="segment 1"):
        ops.edit_audio(audio, [{"startMs": 0, "endMs": 60000}], tmp_path / "out")
    assert not list((tmp_path / "out").glob("*.mp3"))


@needs_ffmpeg
def test_edit_audio_splits(tmp_path):
    audio = tmp_path / "tone.mp3"
    _tone(audio, 3)
    paths = ops.edit_audio(audio, [{"startMs": 0, "endMs": 1000}, {"startMs": 1000, "endMs": 2500}],
                           tmp_path / "out", normalize=False)
    assert [p.name for p in paths] == ["001.mp3", "002.mp3"]
    assert all(p.stat().st_size > 0 for p in paths)


def test_build_course_defaults_to_dry_run(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(ops.catalog, "publish_manifest",
                        lambda settings, path, reviewed_by, write: seen.update(write=write) or {"ok": 1})
    settings = CatalogSettings(tmp_path / "cat", "demo-")
    assert ops.build_course(tmp_path / "m.json", settings, "Nick") == {"ok": 1}
    assert seen["write"] is False
    ops.build_course(tmp_path / "m.json", settings, "Nick", write=True)
    assert seen["write"] is True
