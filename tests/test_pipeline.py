"""Offline checks for transcription segments, TTS and the audio scripts."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from meditation_studio import manifest as manifest_format, providers
from meditation_studio.transcribe import build_segments

HERE = Path(__file__).resolve().parent
PACKAGE_DIR = HERE.parent / "src" / "meditation_studio"


class PipelineTest(unittest.TestCase):
    def test_transcript_units_and_sentence_and_silence_boundaries(self):
        words = [SimpleNamespace(type="word", text=t, start=s, end=e) for t, s, e in [
            ("All", 0.1, 0.3), ("right.", 0.4, 0.8), ("Notice", 1.0, 1.3), ("again", 3.0, 3.4),
        ]]
        words.insert(1, SimpleNamespace(type="spacing"))
        self.assertEqual(build_segments(words), [
            {"startMs": 100, "endMs": 800, "text": "All right."},
            {"startMs": 1000, "endMs": 1300, "text": "Notice"},
            {"startMs": 3000, "endMs": 3400, "text": "again"},
        ])


    def test_transcribe_cli_rejects_none_words_instead_of_crashing(self):
        # A None words list is a malformed response; the CLI must exit 1, not crash.
        from meditation_studio import transcribe
        from conftest import FakeClient
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "audio.mp3"
            audio.write_bytes(b"fake")
            with patch("meditation_studio.providers.elevenlabs_client", return_value=FakeClient(words=None)), \
                 patch.object(sys, "argv", ["transcribe.py", str(audio)]), \
                 self.assertRaises(SystemExit) as ctx, \
                 patch("sys.stderr"):
                transcribe.main()
        self.assertEqual(ctx.exception.code, 1)


    def test_tts_settings_reach_single_and_batch_and_failure_preserves_file(self):
        from meditation_studio import tts
        from conftest import FakeClient
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "001.mp3"
            sections = Path(tmp) / "sections.json"
            sections.write_text('[{"text": "All right."}]')
            client = FakeClient(voices=["Voice"])
            settings = {"stability": 0.2}
            tts.single_mode(client, "Voice", "Welcome", str(output), settings)
            self.assertEqual(client.last_kwargs["voice_settings"].stability, 0.2)
            self.assertEqual(output.read_bytes(), b"audio")
            client.last_kwargs = None
            tts.batch_mode(client, "Voice", str(sections), tmp, settings)
            self.assertEqual(client.last_kwargs["voice_settings"].stability, 0.2)
            failing = FakeClient(voices=["Voice"], fail_on_call=1)
            with self.assertRaises(providers.ProviderError):
                tts.single_mode(failing, "Voice", "Welcome", str(output))
            self.assertEqual(output.read_bytes(), b"audio")


    def test_tts_empty_text_is_rejected_not_routed_to_batch_mode(self):
        # `--text ""` is falsy; it must be rejected, not sent to batch mode.
        from meditation_studio import tts
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "001.mp3"
            with patch.object(sys, "argv", ["tts.py", "--voice", "Test Voice", "--text", "", "-o", str(output)]), \
                 self.assertRaises(SystemExit) as ctx, \
                 patch("sys.stderr"):
                tts.main()
            self.assertEqual(ctx.exception.code, 2)


    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
    def test_real_audio_and_offline_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            audio = directory / "source.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=3", str(audio)], check=True)
            segments = directory / "segments.json"
            segments.write_text('[{"startMs":0,"endMs":2000}]')
            subprocess.run(["bash", str(PACKAGE_DIR / "scripts/audio-split.sh"), str(audio), str(segments), tmp], check=True, capture_output=True)
            subprocess.run(["bash", str(PACKAGE_DIR / "scripts/audio-normalize.sh"), str(directory / "001.mp3"), str(directory / "normalized.mp3")], check=True, capture_output=True)
            self.assertEqual(manifest_format.duration(directory / "normalized.mp3"), 2)
            manifest = directory / "manifest.json"
            manifest.write_text(json.dumps({"author": "Test Teacher", "meditations": [{
                "id": "demo-m1", "metadata": {"suggestedTitle": "One"},
                "sections": [{"id": "demo-m1-a", "function": "body", "audio": "normalized.mp3",
                              "transcript": "Notice the breath."}]}]}))
            catalog_dir = directory / "catalog"
            result = subprocess.run([sys.executable, "-m", "meditation_studio.catalog", "--catalog-dir", str(catalog_dir),
                                     "--id-prefix", "demo-", "publish", str(manifest), "--reviewed-by", "Nick"],
                                    check=True, capture_output=True, text=True)
            self.assertIn("Dry run only", result.stdout)
            self.assertFalse(catalog_dir.exists())
            segments.write_text('[{"startMs":"__import__(123)","endMs":2000}]')
            result = subprocess.run(["bash", str(PACKAGE_DIR / "scripts/audio-split.sh"), str(audio), str(segments), tmp], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            # The 3-second source cannot satisfy an endMs past its actual duration.
            segments.write_text('[{"startMs":0,"endMs":10000}]')
            result = subprocess.run(["bash", str(PACKAGE_DIR / "scripts/audio-split.sh"), str(audio), str(segments), tmp], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"durationMs", result.stderr)



if __name__ == "__main__":
    unittest.main()
