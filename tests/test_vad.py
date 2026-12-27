"""Checks for vad.py.

The unit tests fake `torch`, `silero_vad` and the ffmpeg subprocess: no network, no model.
`VadEndToEndTest` runs the real ffmpeg decode and the real Silero model on a small WAV
generated into a temporary directory; it is skipped only when ffmpeg or torch (with the
PyPI `silero-vad` package from the uv.lock) is not installed.
"""
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAD_PATH = os.path.join(REPO_DIR, "src", "meditation_studio", "vad.py")
PYPROJECT_PATH = os.path.join(REPO_DIR, "pyproject.toml")
LOCK_PATH = os.path.join(REPO_DIR, "uv.lock")


def _load_toml(path):
    try:
        import tomllib
    except ImportError:  # Python 3.10
        import tomli as tomllib
    with open(path, "rb") as f:
        return tomllib.load(f)


def _direct_requirements():
    """pyproject.toml's runtime dependencies (TOML drops the comments)."""
    return _load_toml(PYPROJECT_PATH)["project"]["dependencies"]


def _locked_requirements():
    """uv.lock's packages as (name==version, hashes): every sdist and wheel hash of the package."""
    entries = []
    for package in _load_toml(LOCK_PATH)["package"]:
        if set(package.get("source", {})) & {"editable", "virtual"}:  # the project itself
            continue
        files = ([package["sdist"]] if "sdist" in package else []) + package.get("wheels", [])
        hashes = [f["hash"] for f in files if f.get("hash", "").startswith("sha256:")]
        entries.append((f"{package['name']}=={package['version']}", hashes))
    return entries


def _version(text):
    return tuple(int(n) for n in re.findall(r"\d+", text)[:3])
SAMPLE_RATE = 16000


def fake_modules(samples=SAMPLE_RATE, speech_timestamps=None):
    waveform = Mock(name="waveform")
    waveform.shape = (samples,)
    model = Mock(name="model")
    fake_torch = SimpleNamespace(float32="float32", frombuffer=Mock(return_value=waveform))
    fake_silero = SimpleNamespace(
        load_silero_vad=Mock(return_value=model),
        get_speech_timestamps=Mock(return_value=speech_timestamps or []),
    )
    return fake_torch, fake_silero, waveform, model


def completed(returncode=0, stdout=b"\x00" * 16, stderr=b""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class VadUnitTest(unittest.TestCase):
    def _run(self, run_result, samples=SAMPLE_RATE, speech_timestamps=None, argv=None):
        fake_torch, fake_silero, waveform, model = fake_modules(samples, speech_timestamps)
        run = Mock(side_effect=run_result) if isinstance(run_result, BaseException) else Mock(
            return_value=run_result
        )
        printed = []
        with patch.dict(sys.modules, {"torch": fake_torch, "silero_vad": fake_silero}):
            sys.modules.pop("meditation_studio.vad", None)
            vad = importlib.import_module("meditation_studio.vad")

            with patch.object(sys, "argv", argv or ["vad.py", "audio.wav"]), \
                 patch.object(vad.subprocess, "run", run), \
                 patch("builtins.print", side_effect=lambda *a, **k: printed.append((a, k))):
                try:
                    vad.main()
                    exit_code = None
                except SystemExit as exc:
                    exit_code = exc.code
        return SimpleNamespace(
            run=run, torch=fake_torch, silero=fake_silero, waveform=waveform, model=model,
            printed=printed, exit_code=exit_code,
        )

    def _stderr_text(self, result):
        return "\n".join(
            " ".join(str(part) for part in args)
            for args, kwargs in result.printed
            if kwargs.get("file") is sys.stderr
        )

    def test_decodes_with_ffmpeg_argument_list_to_16k_mono_float32(self):
        raw = struct.pack("<4f", 0.0, 0.25, -0.25, 0.5)
        result = self._run(completed(stdout=raw))

        self.assertIsNone(result.exit_code)
        args, kwargs = result.run.call_args
        cmd = args[0]
        self.assertIsInstance(cmd, list)
        self.assertEqual(cmd[0], "ffmpeg")
        # "file:" stops ffmpeg reading a `name:` prefix in the path as a protocol.
        self.assertEqual(cmd[cmd.index("-i") + 1], "file:audio.wav")
        self.assertEqual(cmd[cmd.index("-ac") + 1], "1")
        self.assertEqual(cmd[cmd.index("-ar") + 1], "16000")
        self.assertEqual(cmd[cmd.index("-f") + 1], "f32le")
        self.assertEqual(cmd[-1], "-")
        self.assertFalse(kwargs.get("shell", False))
        buffer_arg = result.torch.frombuffer.call_args
        self.assertEqual(bytes(buffer_arg.args[0]), raw)
        self.assertEqual(buffer_arg.kwargs["dtype"], "float32")

    def test_missing_ffmpeg_exits_with_an_install_hint(self):
        result = self._run(FileNotFoundError(2, "No such file or directory", "ffmpeg"))

        self.assertEqual(result.exit_code, 1)
        message = self._stderr_text(result)
        self.assertIn("ffmpeg", message)
        self.assertIn("install", message.lower())
        result.silero.load_silero_vad.assert_not_called()

    def test_ffmpeg_failure_reports_its_stderr(self):
        result = self._run(completed(returncode=1, stdout=b"", stderr=b"audio.wav: Invalid data found"))

        self.assertEqual(result.exit_code, 1)
        message = self._stderr_text(result)
        self.assertIn("audio.wav: Invalid data found", message)
        self.assertIn("exit 1", message)
        result.silero.load_silero_vad.assert_not_called()

    def test_empty_decode_is_rejected(self):
        result = self._run(completed(stdout=b""))

        self.assertEqual(result.exit_code, 1)
        self.assertIn("no audio", self._stderr_text(result).lower())
        result.silero.load_silero_vad.assert_not_called()

    def test_truncated_float32_stream_is_rejected(self):
        result = self._run(completed(stdout=b"\x00" * 6))

        self.assertEqual(result.exit_code, 1)
        self.assertIn("truncated", self._stderr_text(result).lower())
        result.torch.frombuffer.assert_not_called()
        result.silero.load_silero_vad.assert_not_called()

    def test_colon_in_filename_is_passed_as_a_file_url_and_reported_verbatim(self):
        result = self._run(
            completed(returncode=1, stdout=b"", stderr=b"boom"),
            argv=["vad.py", "Day 1: Breath.mp3"],
        )

        cmd = result.run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("-i") + 1], "file:Day 1: Breath.mp3")
        self.assertIn("could not decode Day 1: Breath.mp3", self._stderr_text(result))

    def test_runs_pypi_silero_with_the_documented_parameters(self):
        result = self._run(completed())

        result.silero.load_silero_vad.assert_called_once_with()
        args, kwargs = result.silero.get_speech_timestamps.call_args
        self.assertIs(args[0], result.waveform)
        self.assertIs(args[1], result.model)
        self.assertEqual(
            kwargs,
            {
                "threshold": 0.5,
                "min_speech_duration_ms": 250,
                "min_silence_duration_ms": 300,
                "sampling_rate": 16000,
            },
        )

    def test_writes_a_full_speech_and_silence_map(self):
        result = self._run(
            completed(),
            samples=4 * SAMPLE_RATE,
            speech_timestamps=[{"start": 16000, "end": 32000}],
        )

        stdout_json = [a[0] for a, k in result.printed if k.get("file") is not sys.stderr]
        self.assertEqual(
            json.loads(stdout_json[0])["segments"],
            [
                {"startMs": 0, "endMs": 1000, "isSpeech": False, "durationMs": 1000},
                {"startMs": 1000, "endMs": 2000, "isSpeech": True, "durationMs": 1000},
                {"startMs": 2000, "endMs": 4000, "isSpeech": False, "durationMs": 2000},
            ],
        )

    def test_no_torchaudio_or_torch_hub(self):
        with open(VAD_PATH, encoding="utf-8") as f:
            source = f.read()
        for pattern in (
            r"^\s*(import|from)\s+torchaudio\b",
            r"\btorch\.hub\b",
            r"\btrust_repo\b",
            r"\bshell\s*=\s*True\b",
        ):
            match = re.search(pattern, source, re.MULTILINE)
            self.assertIsNone(match, f"vad.py must not contain {pattern!r}")

    def test_dependencies_cap_torch_below_an_unverified_major_line(self):
        torch_lines = [ln for ln in _direct_requirements() if re.match(r"torch\b(?!audio)", ln)]
        self.assertEqual(len(torch_lines), 1, torch_lines)
        self.assertIn("<", torch_lines[0], "torch needs an upper bound: silero-vad loads via torch.jit")
        # GOO-805: 2.13 is the first torch without PYSEC-2025-194 (CVE-2025-3000).
        self.assertIn(">=2.13", torch_lines[0])

    def test_dependencies_pin_silero_vad_from_pypi_without_extras(self):
        requirements = _direct_requirements()
        self.assertIn("silero-vad==6.2.3", requirements)
        self.assertFalse(any(re.match(r"silero-vad\s*\[", r) for r in requirements))
        self.assertFalse(any(r.startswith("torchaudio") for r in requirements))

    def test_lock_pins_every_package_exactly_with_hashes(self):
        # GOO-805: `pip install --require-hashes` refuses a lock entry without one.
        entries = _locked_requirements()
        self.assertGreater(len(entries), 0)
        for pin, hashes in entries:
            self.assertRegex(pin, r"^[A-Za-z0-9._-]+==[^=]+$", pin)
            self.assertTrue(hashes, f"{pin} has no --hash")

    def test_lock_holds_every_direct_dependency(self):
        locked = {pin.split("==")[0].lower() for pin, _ in _locked_requirements()}
        for requirement in _direct_requirements():
            name = re.match(r"[A-Za-z0-9._-]+", requirement).group(0).lower()
            self.assertIn(name, locked, f"{name} is in pyproject.toml but not locked")

    def test_lock_resolves_torch_inside_the_verified_line_and_no_torchaudio(self):
        pins = dict(pin.split("==") for pin, _ in _locked_requirements())
        self.assertGreaterEqual(_version(pins["torch"]), (2, 13, 0))
        self.assertLess(_version(pins["torch"]), (2, 15, 0))
        self.assertEqual(pins["silero-vad"], "6.2.3")
        self.assertNotIn("torchaudio", pins)
        self.assertNotIn("torchcodec", pins)


def _has_real_vad_stack():
    return all(importlib.util.find_spec(name) for name in ("torch", "silero_vad"))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
@unittest.skipUnless(_has_real_vad_stack(), "torch/silero-vad not installed (.venv)")
class VadEndToEndTest(unittest.TestCase):
    """Real ffmpeg decode + real PyPI Silero model on audio generated into a temp dir."""

    def _run_vad(self, audio_path, out_dir):
        out_path = os.path.join(out_dir, "vad.json")
        proc = subprocess.run(
            [sys.executable, VAD_PATH, audio_path, "-o", out_path],
            capture_output=True, text=True, timeout=300,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(out_path, encoding="utf-8") as f:
            return json.load(f)["segments"]

    def _assert_contiguous(self, segments, total_ms):
        self.assertEqual(segments[0]["startMs"], 0)
        self.assertEqual(segments[-1]["endMs"], total_ms)
        for prev, cur in zip(segments, segments[1:]):
            self.assertEqual(prev["endMs"], cur["startMs"])
        for seg in segments:
            self.assertEqual(seg["durationMs"], seg["endMs"] - seg["startMs"])

    def test_generated_44k_stereo_wav_is_decoded_resampled_and_mapped(self):
        # 44.1 kHz stereo exercises ffmpeg's downmix and resample to 16 kHz mono.
        with tempfile.TemporaryDirectory() as tmp:
            wav = os.path.join(tmp, "tone.wav")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                 "sine=frequency=220:sample_rate=44100:duration=3",
                 "-ac", "2", wav],
                check=True,
            )
            segments = self._run_vad(wav, tmp)
        self._assert_contiguous(segments, 3000)

    def test_filename_with_a_colon_decodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = os.path.join(tmp, "take:1.wav")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                 "sine=frequency=220:sample_rate=16000:duration=1", "file:" + wav],
                check=True,
            )
            # Relative path, as a user would type it: `take:1.wav` from the file's directory.
            out_path = os.path.join(tmp, "vad.json")
            proc = subprocess.run(
                [sys.executable, VAD_PATH, "take:1.wav", "-o", out_path],
                capture_output=True, text=True, timeout=300, cwd=tmp,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out_path, encoding="utf-8") as f:
                segments = json.load(f)["segments"]
        self._assert_contiguous(segments, 1000)

    @unittest.skipUnless(shutil.which("say"), "macOS `say` is not available to synthesize speech")
    def test_synthesized_speech_between_silences_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            aiff = os.path.join(tmp, "speech.aiff")
            subprocess.run(
                ["say", "-o", aiff, "Settle in and notice the breath, slowly, all the way in."],
                check=True,
            )
            wav = os.path.join(tmp, "speech.wav")
            # 2 s of silence, the speech, then 2 s of silence.
            subprocess.run(
                ["ffmpeg", "-v", "error", "-i", aiff, "-af",
                 "adelay=2000:all=1,apad=pad_dur=2", "-ar", "16000", "-ac", "1", wav],
                check=True,
            )
            with wave.open(wav) as w:
                total_ms = int(w.getnframes() / w.getframerate() * 1000)
            segments = self._run_vad(wav, tmp)
        self._assert_contiguous(segments, total_ms)
        speech = [s for s in segments if s["isSpeech"]]
        self.assertTrue(speech, segments)
        self.assertGreaterEqual(speech[0]["startMs"], 1500)
        self.assertLessEqual(speech[-1]["endMs"], total_ms - 1500)


if __name__ == "__main__":
    unittest.main()
