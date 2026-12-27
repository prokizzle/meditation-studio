"""MCP server tests: the real server over an in-memory session, with the heavy ops patched or faked."""
import asyncio
import json
import time

import pytest
from mcp import Client

from meditation_studio import ops, server


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv(server.JOBS_DIR_ENV, str(tmp_path / "jobs"))
    monkeypatch.setattr(ops, "require_ffmpeg", lambda: None)
    monkeypatch.setattr(server.providers, "elevenlabs_client", lambda: object())


def call(tool, arguments):
    async def run():
        async with Client(server.mcp) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(run())


def payload(result):
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def test_lists_five_tools():
    async def run():
        async with Client(server.mcp) as client:
            return await client.list_tools()

    names = {t.name for t in asyncio.run(run()).tools}
    assert names == {"process_recording", "voice_script", "edit_audio", "build_course", "job_status"}


def test_process_recording_returns_job_immediately(tmp_path, monkeypatch):
    audio = tmp_path / "talk.mp3"
    audio.write_bytes(b"x")

    def slow(audio, out_dir, *, skip_vad=False, progress=ops.noop, **_):
        time.sleep(2)
        return {"sections": [], "durationMs": 1}

    monkeypatch.setattr(ops, "process_recording", slow)
    started = time.monotonic()
    job_id = payload(call("process_recording", {"audio_path": str(audio), "out_dir": str(tmp_path / "o")}))["job_id"]
    assert time.monotonic() - started < 0.5
    assert payload(call("job_status", {"job_id": job_id}))["state"] == "running"

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = payload(call("job_status", {"job_id": job_id}))
        if status["state"] != "running":
            break
        time.sleep(0.2)
    assert status["state"] == "done"
    assert status["result"]["durationMs"] == 1


def test_missing_input_file_is_tool_error(tmp_path):
    result = call("process_recording", {"audio_path": str(tmp_path / "nope.mp3"), "out_dir": str(tmp_path)})
    assert result.is_error
    assert "nope.mp3" in result.content[0].text


def test_voice_script_reads_sections_file(tmp_path, monkeypatch):
    sections = tmp_path / "sections.json"
    sections.write_text(json.dumps([{"text": "Breathe."}]))
    seen = {}

    def fake(sections, voice, out_dir, *, progress=ops.noop, **_):
        seen.update(sections=sections, voice=voice)
        return {"files": []}

    monkeypatch.setattr(ops, "voice_script", fake)
    job_id = payload(call("voice_script", {"sections_path": str(sections), "voice": "Aria",
                                           "out_dir": str(tmp_path / "o")}))["job_id"]
    for _ in range(50):
        if payload(call("job_status", {"job_id": job_id}))["state"] == "done":
            break
        time.sleep(0.1)
    assert seen == {"sections": [{"text": "Breathe."}], "voice": "Aria"}


def test_voice_script_missing_key_fails_before_job(tmp_path, monkeypatch):
    sections = tmp_path / "s.json"
    sections.write_text("[]")

    def no_key():
        raise server.providers.ProviderError("ELEVENLABS_API_KEY is not set.")

    monkeypatch.setattr(server.providers, "elevenlabs_client", no_key)
    result = call("voice_script", {"sections_path": str(sections), "voice": "Aria", "out_dir": str(tmp_path)})
    assert result.is_error
    assert "ELEVENLABS_API_KEY" in result.content[0].text
    assert not (tmp_path / "jobs").exists()


def test_voice_script_bad_sections_file_is_tool_error(tmp_path):
    sections = tmp_path / "s.json"
    sections.write_text('{"not": "a list"}')
    result = call("voice_script", {"sections_path": str(sections), "voice": "Aria", "out_dir": str(tmp_path)})
    assert result.is_error


def test_unknown_job_is_tool_error():
    assert call("job_status", {"job_id": "nope"}).is_error


def test_build_course_defaults_to_dry_run(tmp_path, monkeypatch):
    seen = {}

    def fake(manifest_path, settings, reviewed_by, write=False):
        seen.update(write=write, prefix=settings.id_prefix, reviewed_by=reviewed_by)
        return {"files_written": [], "reviewed_by": reviewed_by}

    monkeypatch.setattr(ops, "build_course", fake)
    result = call("build_course", {"manifest_path": str(tmp_path / "m.json"), "catalog_dir": str(tmp_path / "c"),
                                   "id_prefix": "demo-", "reviewed_by": "Pat"})
    assert not result.is_error
    assert seen == {"write": False, "prefix": "demo-", "reviewed_by": "Pat"}


def test_edit_audio_returns_file_strings(tmp_path, monkeypatch):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")
    monkeypatch.setattr(ops, "edit_audio", lambda *a, **k: [tmp_path / "1.mp3"])
    out = payload(call("edit_audio", {"audio_path": str(audio), "segments": [{"startMs": 0, "endMs": 1}],
                                      "out_dir": str(tmp_path)}))
    assert out == {"files": [str(tmp_path / "1.mp3")]}
