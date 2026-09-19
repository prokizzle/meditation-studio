"""Offline checks for vad.py's Torch Hub usage. No network, no real model load."""
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def fake_torchaudio():
    waveform = Mock()
    waveform.shape = (1, 16000)
    waveform.squeeze.return_value = waveform
    return waveform, SimpleNamespace(
        load=Mock(return_value=(waveform, 16000)),
        transforms=SimpleNamespace(Resample=Mock()),
    )


class VadTest(unittest.TestCase):
    def test_torch_hub_load_uses_a_pinned_full_sha_ref(self):
        get_speech_timestamps = Mock(return_value=[])
        five_utils = [get_speech_timestamps, Mock(), Mock(), Mock(), Mock()]
        fake_torch = SimpleNamespace(
            hub=SimpleNamespace(load=Mock(return_value=(Mock(), five_utils))),
        )
        _, fake_torchaudio_mod = fake_torchaudio()
        with patch.dict(sys.modules, {"torch": fake_torch, "torchaudio": fake_torchaudio_mod}):
            sys.modules.pop("vad", None)
            import vad

            with patch.object(sys, "argv", ["vad.py", "audio.wav"]), \
                 patch("builtins.print"):
                vad.main()

        self.assertEqual(fake_torch.hub.load.call_count, 1)
        args, kwargs = fake_torch.hub.load.call_args
        source = args[0]
        self.assertIn(":", source, "Torch Hub source must pin a ref, not just owner/repo")
        repo, ref = source.split(":", 1)
        self.assertEqual(repo, "snakers4/silero-vad")
        self.assertTrue(FULL_SHA_RE.match(ref), f"ref must be a full 40-char commit SHA, got: {ref!r}")
        self.assertEqual(args[1], "silero_vad")
        self.assertTrue(kwargs.get("trust_repo"))

    def _run_with_hub_load_result(self, hub_load_result):
        fake_torch = SimpleNamespace(
            hub=SimpleNamespace(load=Mock(return_value=hub_load_result)),
        )
        _, fake_torchaudio_mod = fake_torchaudio()
        with patch.dict(sys.modules, {"torch": fake_torch, "torchaudio": fake_torchaudio_mod}):
            sys.modules.pop("vad", None)
            import vad

            with patch.object(sys, "argv", ["vad.py", "audio.wav"]), \
                 patch("sys.stderr"), \
                 self.assertRaises(SystemExit) as ctx:
                vad.main()
        self.assertEqual(ctx.exception.code, 1)

    def test_torch_hub_load_wrong_top_level_shape_is_rejected(self):
        # Not a 2-tuple of (model, utils) at all.
        self._run_with_hub_load_result(Mock())

    def test_torch_hub_load_wrong_utils_count_is_rejected(self):
        # (model, utils) but utils is missing the expected 5 helpers.
        self._run_with_hub_load_result((Mock(), [Mock()]))

    def test_torch_hub_load_non_callable_get_speech_timestamps_is_rejected(self):
        # Right shape and count, but utils[0] is not actually callable.
        self._run_with_hub_load_result((Mock(), ["not-callable", Mock(), Mock(), Mock(), Mock()]))


if __name__ == "__main__":
    unittest.main()
