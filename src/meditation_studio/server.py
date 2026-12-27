"""The MCP server: five tools over the operations in `ops`, on stdio.

Long work (`process_recording`, `voice_script`) runs as a background job; the tool returns a job id
at once and `job_status` reports progress. Preconditions are checked before a job starts, so a
missing file, key or ffmpeg is a tool error naming what to fix.
"""

import functools
import json
import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from meditation_studio import ops, providers
from meditation_studio.catalog import CatalogSettings
from meditation_studio.jobs import DEFAULT_ROOT, JobStore

JOBS_DIR_ENV = "MEDITATION_STUDIO_JOBS_DIR"

mcp = MCPServer("meditation-studio")


def tool():
    """Register a tool whose failures reach the client as a tool error carrying the message.

    The SDK hides the text of any exception but ToolError, and these messages say what to set or fix.
    """
    def wrap(fn):
        @functools.wraps(fn)
        def run(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as exc:
                raise ToolError(str(exc) or type(exc).__name__) from exc

        return mcp.tool()(run)

    return wrap


def _jobs():
    return JobStore(os.environ.get(JOBS_DIR_ENV) or DEFAULT_ROOT)


def _require_file(path, what):
    if not Path(path).is_file():
        raise FileNotFoundError(f"{what} not found: {path}")


@tool()
def process_recording(audio_path: str, out_dir: str, skip_vad: bool = False) -> dict:
    """Transcribe a recording, map its speech and silence, and draft sections. Starts a job; poll job_status."""
    _require_file(audio_path, "Audio file")
    ops.require_ffmpeg()
    providers.elevenlabs_client()
    job_id = _jobs().start(
        "process_recording",
        lambda progress: ops.process_recording(audio_path, out_dir, skip_vad=skip_vad, progress=progress),
    )
    return {"job_id": job_id}


def _load_sections(sections_path):
    _require_file(sections_path, "Sections file")
    try:
        sections = json.loads(Path(sections_path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Sections file {sections_path} is not valid JSON: {exc}") from exc
    if not isinstance(sections, list):
        raise ValueError(f"Sections file {sections_path} must hold a JSON list of {{\"text\": ...}} objects.")
    return sections


@tool()
def voice_script(sections_path: str, voice: str, out_dir: str) -> dict:
    """Voice the sections in a JSON file (a list of {"text": ...}) with the named voice. Starts a job; poll job_status."""
    sections = _load_sections(sections_path)
    ops.require_ffmpeg()
    client = providers.elevenlabs_client()
    job_id = _jobs().start(
        "voice_script",
        lambda progress: ops.voice_script(sections, voice, out_dir, progress=progress, client=client),
    )
    return {"job_id": job_id}


@tool()
def edit_audio(audio_path: str, segments: list[dict], out_dir: str, normalize: bool = True) -> dict:
    """Cut a recording into one mp3 per {startMs, endMs} segment, levelled to -16 LUFS unless normalize is false."""
    paths = ops.edit_audio(audio_path, segments, out_dir, normalize=normalize)
    return {"files": [str(p) for p in paths]}


@tool()
def build_course(manifest_path: str, catalog_dir: str, id_prefix: str, reviewed_by: str, write: bool = False) -> dict:
    """Validate a manifest and merge it into the catalog folder. A dry run unless write is true."""
    settings = CatalogSettings(catalog_dir, id_prefix)
    return ops.build_course(manifest_path, settings, reviewed_by, write=write)


@tool()
def job_status(job_id: str) -> dict:
    """State, progress, result and error of a job started by process_recording or voice_script."""
    try:
        return _jobs().status(job_id)
    except KeyError:
        raise ValueError(f"Unknown job id: {job_id}") from None


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
