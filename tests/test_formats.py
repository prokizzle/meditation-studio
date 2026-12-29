"""The frozen manifest and catalog formats (docs/FORMATS.md): what prepare accepts and refuses."""
import copy
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import zlib
from unittest.mock import patch

import pytest

from meditation_studio import catalog, manifest as manifest_format

PREFIX = "demo-"


def bundle():
    return {"course": {"id": "demo-test", "title": "Test course"}, "author": "Test Teacher", "meditations": [{
        "id": "demo-test-day-1", "metadata": {
            "suggestedTitle": "Teacher's practice \\ '); DROP TABLE chunks; --", "themes": ["awareness"],
        }, "sections": [{"id": "demo-test-intro", "function": "intro", "audio": "001.mp3",
                         "transcript": "All right. Let's settle in."}],
    }]}


def png(width, height, shade=0x80):
    """A real PNG of the given size, one grey shade throughout (shades keep test files distinct)."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes([shade]) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def sessioned():
    """Studio's course shape synthetic: a talk then a meditation, and a bonus meditation alone."""
    def meditation(n):
        return {"id": f"demo-test-med-{n}", "metadata": {"suggestedTitle": f"Practice {n}"},
                "sections": [{"id": f"demo-test-med-{n}-body", "function": "body", "audio": "001.mp3",
                              "transcript": "Synthetic."},
                             {"id": f"demo-test-med-{n}-end", "function": "closing", "audio": "002.mp3",
                              "transcript": "Synthetic.", "groundingEnd": True}]}
    return {
        "course": {"id": "demo-test", "title": "Test course", "description": "Synthetic.", "cover": "art/course.png"},
        "author": "Test Teacher",
        "meditations": [meditation(1), meditation(2)],
        "sessions": [
            {"order": 1, "id": "demo-test-s1", "title": "Session one", "description": "Begin.",
             "talk": {"id": "demo-test-talk-1", "title": "Talk one", "audio": "talks/talk-1.mp3",
                      "cover": "art/talk-1.png"},
             "meditationId": "demo-test-med-1", "notice": "A synthetic notice.", "cover": "art/s1.png"},
            {"order": 2, "id": "demo-test-s2", "title": "Bonus", "meditationId": "demo-test-med-2",
             "notice": "A synthetic notice."},
        ],
    }


class ManifestTest(unittest.TestCase):
    def test_prepare_rejects_audio_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manifest_format, "duration", return_value=3):
            root = Path(tmp)
            manifest_dir = root / "manifest-dir"
            manifest_dir.mkdir()
            private = root / "private.mp3"
            private.write_bytes(b"secret")

            def with_audio(audio):
                m = bundle()
                m["meditations"][0]["sections"][0]["audio"] = audio
                return m

            with self.assertRaisesRegex(ValueError, "escapes manifest directory"):
                manifest_format.prepare(with_audio("../private.mp3"), manifest_dir, PREFIX)

            with self.assertRaisesRegex(ValueError, "escapes manifest directory"):
                manifest_format.prepare(with_audio(str(private)), manifest_dir, PREFIX)

            symlink = manifest_dir / "sneaky.mp3"
            symlink.symlink_to(private)
            with self.assertRaisesRegex(ValueError, "escapes manifest directory"):
                manifest_format.prepare(with_audio("sneaky.mp3"), manifest_dir, PREFIX)

            nested = manifest_dir / "day-1"
            nested.mkdir()
            (nested / "001.mp3").write_bytes(b"test")
            rows, uploads = manifest_format.prepare(with_audio("day-1/001.mp3"), manifest_dir, PREFIX)
            self.assertEqual(len(uploads), 1)
            self.assertEqual(rows["chunks"][0]["duration"], 3)

    def test_chunk_built_meditation_duration_is_floored_at_ten_minutes(self):
        # Chunks plus silences run at least 10:00; speech longer than that sets it, with five
        # seconds between each pair of chunks.
        self.assertEqual(manifest_format.CHUNK_SESSION_FLOOR_SECONDS, 600)
        self.assertEqual(manifest_format.MIN_FLOORED_CHUNKS, 2)
        self.assertEqual(manifest_format.MIN_CHUNK_GAP_SECONDS, 5)
        # The closing bell's gap and ring, kept bell on or off.
        self.assertEqual(manifest_format.CLOSING_BELL_RESERVE_SECONDS, 13)
        manifest = bundle()
        manifest["meditations"][0]["sections"].append({"id": "demo-test-body", "function": "body",
            "audio": "002.mp3", "transcript": "Notice the breath."})
        for speech in (3, 700):
            with tempfile.TemporaryDirectory() as tmp, patch.object(manifest_format, "duration", return_value=speech):
                directory = Path(tmp)
                (directory / "001.mp3").write_bytes(b"test")
                (directory / "002.mp3").write_bytes(b"test2")
                rows, _ = manifest_format.prepare(manifest, directory, PREFIX)
                mid = rows["meditations"][0]["id"]
                own = [c["duration"] for c in rows["chunks"] if c["meditation_id"] == mid]
                expected = max(sum(own) + 5 * (len(own) - 1) + 13, 600)
                self.assertEqual(rows["meditations"][0]["duration"], expected, f"speech {speech}s")
                if speech == 700:
                    self.assertEqual(expected, 1418)

    def test_one_section_meditation_keeps_its_recorded_length(self):
        # A player adds silence only between chunks, so a lone chunk ends with its speech and
        # the catalog lists it at that length.
        with tempfile.TemporaryDirectory() as tmp, patch.object(manifest_format, "duration", return_value=240):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            rows, _ = manifest_format.prepare(bundle(), directory, PREFIX)
            self.assertEqual(rows["meditations"][0]["duration"], 240)

    def test_manifest_mapping_and_assets_are_named_by_their_hash(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manifest_format, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            manifest = bundle()
            manifest["templates"] = [{"id": "demo-rescue", "function": "body", "isRescue": True,
                "audio": "001.mp3", "transcript": "Come back."}]
            rows, files = manifest_format.prepare(manifest, directory, PREFIX)
            # One section is never floored; it plays as recorded.
            self.assertEqual(rows["meditations"][0]["duration"], 3)
            self.assertEqual(rows["chunks"][1]["function"], "rescue")
            self.assertIsNone(rows["chunks"][1]["meditation_id"])
            self.assertEqual(len(files), 1)
            self.assertEqual(rows["courses"][0]["meditation_ids"], ["demo-test-day-1"])
            self.assertEqual(manifest_format.prepare(copy.deepcopy(manifest), directory, PREFIX)[0], rows)
            # Rows name the file by its sha256, relative to the catalog.
            for row in rows["chunks"]:
                self.assertRegex(row["audio_url"], r"^audio/[0-9a-f]{64}\.mp3$")
                self.assertEqual(files[row["audio_url"]], (directory / "001.mp3").resolve())
            manifest["templates"][0]["id"] = "demo-test-intro"
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                manifest_format.prepare(manifest, directory, PREFIX)
            with self.assertRaises(ValueError):
                manifest_format.identifier("../escape", PREFIX)

    def test_duration_refuses_an_empty_or_unreadable_recording(self):
        # A talk or chunk row's duration must be positive: the app plays whole audio only with a
        # known length.
        for reported in ("0\n", "-1\n", "nan\n", "inf\n"):
            with patch.object(manifest_format.subprocess, "check_output", return_value=reported):
                with self.assertRaisesRegex(ValueError, "Invalid audio duration"):
                    manifest_format.duration(Path("talk.mp3"))
        with patch.object(manifest_format.subprocess, "check_output", return_value="0.4\n"):
            self.assertEqual(manifest_format.duration(Path("talk.mp3")), 1)



class ChunkTagTest(unittest.TestCase):
    """Chunk tags reach the row columns, and bad values stop before anything is written."""

    def prepare(self, manifest):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manifest_format, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            (directory / "002.mp3").write_bytes(b"test2")
            return manifest_format.prepare(manifest, directory, PREFIX)[0]

    def wrapped(self):
        manifest = bundle()
        sections = []
        for i, (role, depth) in enumerate([("check_in", "standard"), ("permission", "standard"),
                                           ("deeper", "deeper"), ("grounding", "standard")]):
            sections.append({"id": f"demo-test-w{i}", "function": "body", "audio": "001.mp3",
                             "transcript": "Synthetic.", "depth": depth, "wrapGroup": "w1", "wrapRole": role})
        manifest["meditations"][0]["sections"] = sections
        return manifest

    def test_untagged_sections_take_the_defaults(self):
        rows = self.prepare(bundle())
        chunk = rows["chunks"][0]
        self.assertEqual({k: chunk[k] for k in ("source", "phase", "themes", "depth", "wrap_group",
                                                "wrap_role", "stretchable", "course_only", "health_flag")},
                         {"source": "recorded", "phase": None, "themes": [], "depth": "standard",
                          "wrap_group": None, "wrap_role": None, "stretchable": False, "course_only": False,
                          "health_flag": None})
        self.assertEqual(rows["meditations"][0]["source"], "recorded")

    def test_section_tags_map_to_columns(self):
        manifest = bundle()
        manifest["meditations"][0]["sections"][0].update({
            "phase": "settling", "themes": ["breath", "body"], "stretchable": True,
            "courseOnly": True, "healthFlag": "topic", "source": "recorded"})
        chunk = self.prepare(manifest)["chunks"][0]
        self.assertEqual((chunk["phase"], chunk["themes"], chunk["stretchable"], chunk["course_only"], chunk["health_flag"]),
                         ("settling", ["breath", "body"], True, True, "topic"))

    def test_a_wrapped_deeper_chunk_is_accepted(self):
        chunks = self.prepare(self.wrapped())["chunks"]
        self.assertEqual([c["wrap_role"] for c in chunks], ["check_in", "permission", "deeper", "grounding"])
        self.assertEqual(chunks[2]["depth"], "deeper")

    def test_manifest_level_source(self):
        manifest = bundle()
        manifest["source"] = "ai_voice"
        rows = self.prepare(manifest)
        self.assertEqual(rows["chunks"][0]["source"], "ai_voice")
        self.assertEqual(rows["meditations"][0]["source"], "ai_voice")

    def second_meditation(self, **fields):
        return {"id": "demo-test-day-2", "metadata": {"suggestedTitle": "Second practice"},
                "sections": [{"id": "demo-test-day-2-body", "function": "body", "audio": "002.mp3",
                              "transcript": "Synthetic."}], **fields}

    def test_a_meditation_source_overrides_the_bundle_default(self):
        manifest = bundle()
        del manifest["course"]
        manifest["meditations"][0]["source"] = "ai_voice"
        manifest["meditations"].append(self.second_meditation())
        rows = self.prepare(manifest)
        self.assertEqual({m["id"]: m["source"] for m in rows["meditations"]},
                         {"demo-test-day-1": "ai_voice", "demo-test-day-2": "recorded"})
        # A meditation's untagged sections take its source, not the bundle's.
        self.assertEqual({c["id"]: c["source"] for c in rows["chunks"]},
                         {"demo-test-intro": "ai_voice", "demo-test-day-2-body": "recorded"})

    def test_a_course_cannot_hold_an_ai_voiced_meditation_among_recorded_ones(self):
        manifest = bundle()
        manifest["meditations"].append(self.second_meditation(source="ai_voice"))
        with self.assertRaisesRegex(ValueError, "mix"):
            self.prepare(manifest)

    def test_bad_meditation_source_fails_before_any_upload(self):
        manifest = bundle()
        manifest["meditations"][0]["source"] = "cloned"
        with self.assertRaisesRegex(ValueError, "source"):
            self.prepare(manifest)

    def test_bad_tags_fail_before_any_upload(self):
        cases = [
            ({"source": "cloned"}, "source"),
            ({"depth": "deepest"}, "depth"),
            ({"healthFlag": "maybe"}, "health"),
            ({"phase": "Opening Part"}, "phase"),
            ({"themes": "breath"}, "themes"),
            ({"themes": [None]}, "themes"),
            ({"themes": [""]}, "themes"),
            ({"themes": ["breath", "  "]}, "themes"),
            ({"themes": ["Self Care"]}, "themes"),
            ({"themes": ["self-care"]}, "themes"),
            ({"stretchable": "yes"}, "stretchable"),
            ({"courseOnly": 1}, "courseOnly"),
            ({"wrapGroup": "w1"}, "wrap"),
            ({"wrapGroup": "w1", "wrapRole": "aftercare"}, "wrap"),
            ({"depth": "deeper"}, "wrap"),
            ({"wrapGroup": "w1", "wrapRole": "deeper"}, "wrap"),
        ]
        for tags, message in cases:
            with self.subTest(tags=tags):
                manifest = bundle()
                manifest["meditations"][0]["sections"][0].update(tags)
                with self.assertRaisesRegex(ValueError, message):
                    self.prepare(manifest)

    def test_unwrapped_deeper_meditation_and_deeper_template_are_refused(self):
        manifest = self.wrapped()
        del manifest["meditations"][0]["sections"][3]
        with self.assertRaisesRegex(ValueError, "wrapped"):
            self.prepare(manifest)
        manifest = bundle()
        manifest["templates"] = [{"id": "demo-test-tpl", "function": "body", "audio": "002.mp3",
                                  "transcript": "Synthetic.", "depth": "deeper", "wrapGroup": "w1", "wrapRole": "deeper"}]
        with self.assertRaisesRegex(ValueError, "template"):
            self.prepare(manifest)

    def test_mixed_sources_in_one_meditation_are_refused(self):
        manifest = bundle()
        manifest["meditations"][0]["sections"].append({"id": "demo-test-ai", "function": "body", "audio": "002.mp3",
                                                       "transcript": "Synthetic.", "source": "ai_voice"})
        with self.assertRaisesRegex(ValueError, "mix"):
            self.prepare(manifest)


class SessionTest(unittest.TestCase):
    """A course of sessions (talk played whole, then meditation), whole-audio talks and cover art."""

    def prepare(self, manifest, files=None):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manifest_format, "duration", return_value=7):
            directory = Path(tmp)
            defaults = {"001.mp3": b"one", "002.mp3": b"two", "talks/talk-1.mp3": b"talk",
                        "art/course.png": png(1024, 1024, 0x10), "art/talk-1.png": png(1024, 1024, 0x20),
                        "art/s1.png": png(1024, 1024, 0x30)}
            for name, data in {**defaults, **(files or {})}.items():
                (directory / name).parent.mkdir(parents=True, exist_ok=True)
                (directory / name).write_bytes(data)
            return manifest_format.prepare(manifest, directory, PREFIX)

    def fails(self, manifest, message, files=None):
        with self.assertRaisesRegex(ValueError, message):
            self.prepare(manifest, files)

    def test_sessions_map_to_session_rows_and_the_talk_to_a_whole_audio_talk_row(self):
        rows, files = self.prepare(sessioned())
        s1, s2 = rows["sessions"]
        self.assertEqual({k: s1[k] for k in ("id", "course_id", "order_index", "title", "description",
                                             "talk_id", "meditation_id", "notice")},
                         {"id": "demo-test-s1", "course_id": "demo-test", "order_index": 1,
                          "title": "Session one", "description": "Begin.", "talk_id": "demo-test-talk-1",
                          "meditation_id": "demo-test-med-1", "notice": "A synthetic notice."})
        self.assertRegex(s1["cover_asset"], r"^covers/[0-9a-f]{64}\.png$")
        self.assertEqual((s2["talk_id"], s2["cover_asset"], s2["description"]), (None, None, ""))
        [talk] = rows["talks"]
        self.assertEqual((talk["id"], talk["duration"], talk["title"], talk["source"]),
                         ("demo-test-talk-1", 7, "Talk one", "recorded"))
        self.assertRegex(talk["audio_url"], r"^audio/[0-9a-f]{64}\.mp3$")
        self.assertRegex(talk["cover_asset"], r"\.png$")
        self.assertFalse([c for c in rows["chunks"] if c["meditation_id"] == "demo-test-talk-1"])
        # A talk is never a meditation row: shipped builds list every meditation and would show it alone.
        self.assertEqual([m["id"] for m in rows["meditations"]], ["demo-test-med-1", "demo-test-med-2"])
        # Shipped builds read meditation_ids alone and play every id as a lesson: meditations only.
        self.assertEqual(rows["courses"][0]["meditation_ids"], ["demo-test-med-1", "demo-test-med-2"])
        self.assertRegex(rows["courses"][0]["cover_asset"], r"\.png$")
        self.assertEqual(sorted(k.rsplit(".", 1)[1] for k in files), ["mp3", "mp3", "mp3", "png", "png", "png"])
        for table in ("meditations", "talks", "chunks", "courses", "sessions"):
            self.assertEqual(len({tuple(sorted(row)) for row in rows[table]}), 1, table)

    def test_sessions_are_ordered_by_their_order_not_by_manifest_position(self):
        manifest = sessioned()
        manifest["sessions"].reverse()
        rows, _ = self.prepare(manifest)
        self.assertEqual(rows["courses"][0]["meditation_ids"], ["demo-test-med-1", "demo-test-med-2"])

    def test_a_flat_course_has_no_sessions_and_keeps_every_meditation(self):
        rows, _ = self.prepare(bundle(), {"001.mp3": b"test"})
        self.assertEqual(rows["sessions"], [])
        self.assertEqual(rows["courses"][0]["meditation_ids"], ["demo-test-day-1"])
        self.assertIsNone(rows["courses"][0]["cover_asset"])
        self.assertIsNone(rows["meditations"][0]["cover_asset"])
        self.assertEqual(rows["talks"], [])

    def test_a_session_meditation_ends_on_a_grounding_chunk(self):
        manifest = sessioned()
        del manifest["meditations"][1]["sections"][1]["groundingEnd"]
        self.fails(manifest, "grounding")
        # The grounding chunk is the last one, not merely present.
        manifest = sessioned()
        manifest["meditations"][0]["sections"].reverse()
        self.fails(manifest, "grounding")
        # A wrap group's grounding role ends a meditation as well as Studio's groundingEnd tag.
        manifest = sessioned()
        end = manifest["meditations"][0]["sections"][1]
        del end["groundingEnd"]
        end.update({"wrapGroup": "w1", "wrapRole": "grounding"})
        self.prepare(manifest)
        manifest["meditations"][0]["sections"][1]["groundingEnd"] = "yes"
        self.fails(manifest, "groundingEnd")

    def test_session_validation(self):
        cases = []
        m = sessioned(); del m["course"]; cases.append((m, "course"))
        m = sessioned(); m["sessions"] = []; cases.append((m, "session"))
        m = sessioned(); m["sessions"][1]["order"] = 3; cases.append((m, "order"))
        m = sessioned(); m["sessions"][1]["order"] = 1; cases.append((m, "order"))
        m = sessioned(); m["sessions"][1]["order"] = "2"; cases.append((m, "order"))
        m = sessioned(); m["sessions"][1]["meditationId"] = "demo-test-elsewhere"; cases.append((m, "not a meditation"))
        m = sessioned(); m["sessions"][1]["meditationId"] = "demo-test-med-1"; cases.append((m, "more than one session"))
        m = sessioned(); m["sessions"][1]["meditationId"] = "demo-test-talk-1"; cases.append((m, "not a meditation"))
        m = sessioned(); del m["sessions"][1]; cases.append((m, "in no session"))
        m = sessioned(); del m["sessions"][1]["notice"]; cases.append((m, "notice"))
        m = sessioned(); m["sessions"][1]["notice"] = "  "; cases.append((m, "notice"))
        m = sessioned(); m["sessions"][1]["title"] = ""; cases.append((m, "title"))
        m = sessioned(); m["sessions"][1]["id"] = "demo-test-med-1"; cases.append((m, "Duplicate"))
        m = sessioned(); m["sessions"][0]["talk"]["id"] = "demo-test-med-2"; cases.append((m, "Duplicate"))
        m = sessioned(); del m["sessions"][0]["talk"]["title"]; cases.append((m, "title"))
        m = sessioned(); m["sessions"][0]["talk"]["audio"] = "../talk.mp3"; cases.append((m, "escapes"))
        m = sessioned(); m["sessions"][0]["talk"]["audio"] = "talks/talk-1.wav"; cases.append((m, "MP3"))
        m = sessioned(); m["sessions"][0]["talk"]["sections"] = []; cases.append((m, "whole"))
        m = sessioned(); m["sessions"][0]["talk"]["source"] = "ai_voice"; cases.append((m, "mix"))
        for manifest, message in cases:
            with self.subTest(message=message):
                self.fails(manifest, message)

    def test_cover_art_is_a_1024_square_png_inside_the_manifest_directory(self):
        self.fails(sessioned(), "1024", {"art/course.png": png(512, 512)})
        self.fails(sessioned(), "1024", {"art/s1.png": png(1024, 768)})
        self.fails(sessioned(), "PNG", {"art/talk-1.png": b"GIF89a not a png"})
        manifest = sessioned()
        manifest["course"]["cover"] = "art/course.jpg"
        self.fails(manifest, "PNG", {"art/course.jpg": png(1024, 1024)})
        manifest = sessioned()
        manifest["sessions"][0]["cover"] = "../outside.png"
        self.fails(manifest, "escapes")

    def test_a_talk_only_bundle_needs_no_chunked_template(self):
        # Talks produce no chunks; the bundle is still content (critic #20 on the old 'no chunks' refusal).
        manifest = sessioned()
        rows, _ = self.prepare(manifest)
        self.assertTrue(rows["talks"])
        self.fails({"course": {"id": "demo-test", "title": "Empty"}}, "meditations, talks or templates")


    def test_a_meditation_may_name_its_cover_and_a_republish_never_blanks_one(self):
        manifest = sessioned()
        manifest["meditations"][0]["cover"] = "art/s1.png"
        rows, _ = self.prepare(manifest)
        self.assertRegex(rows["meditations"][0]["cover_asset"], r"\.png$")
        self.assertIsNone(rows["meditations"][1]["cover_asset"])

    def test_one_id_for_two_entities_of_a_manifest_is_refused(self):
        manifest = sessioned()
        manifest["sessions"][0]["talk"]["id"] = "demo-test-med-2"
        self.fails(manifest, "Duplicate ID: demo-test-med-2")
        manifest = sessioned()
        manifest["sessions"][1]["id"] = "demo-test-talk-1"
        self.fails(manifest, "Duplicate ID: demo-test-talk-1")

    def test_a_meditation_or_talk_without_an_author_is_refused(self):
        # No built-in author: a manifest names one, at the top level or per meditation and talk.
        manifest = sessioned()
        del manifest["author"]
        manifest["meditations"][0]["author"] = "Test Teacher"
        manifest["meditations"][1]["author"] = "Test Teacher"
        self.fails(manifest, "Expected nonempty author for demo-test-talk-1")
        manifest["sessions"][0]["talk"]["author"] = "Test Teacher"
        del manifest["meditations"][1]["author"]
        self.fails(manifest, "Expected nonempty author for demo-test-med-2")

    def test_null_optional_text_is_written_as_empty_or_its_default(self):
        # Sentry on #1033: an explicit null reached NOT NULL columns.
        manifest = sessioned()
        manifest["sessions"][0]["description"] = None
        manifest["course"]["description"] = None
        manifest["sessions"][0]["talk"]["author"] = None
        manifest["meditations"][0]["author"] = None
        manifest["meditations"][0]["metadata"]["themes"] = None
        rows, _ = self.prepare(manifest)
        self.assertEqual(rows["sessions"][0]["description"], "")
        self.assertEqual(rows["courses"][0]["description"], "")
        self.assertEqual(rows["talks"][0]["author"], "Test Teacher")
        self.assertEqual(rows["meditations"][0]["author"], "Test Teacher")
        self.assertEqual(rows["meditations"][0]["theme"], "")





# --- the frozen formats, end to end ----------------------------------------------------------------

REPO = Path(__file__).resolve().parent.parent


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_skills", REPO / "scripts" / "check-skills.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The names live outside the repo: see scripts/check-skills.py.
_checker = _load_checker()
FORBIDDEN_RE = _checker.forbidden_regex(_checker.load_forbidden_names(REPO))
needs_forbidden_names = pytest.mark.skipif(FORBIDDEN_RE is None, reason="no forbidden names configured")


def write_demo(directory, prefix=PREFIX):
    """A one-meditation manifest with its audio, ids starting with `prefix`."""
    (directory / "a.mp3").write_bytes(b"mp3:a")
    manifest = {
        "author": "Test Teacher",
        "meditations": [{"id": f"{prefix}m1", "metadata": {"suggestedTitle": "One"},
                         "sections": [{"id": f"{prefix}m1-a", "function": "body", "audio": "a.mp3",
                                       "transcript": "Notice the breath."}]}],
    }
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest))
    return path


@pytest.fixture
def fixed_duration():
    with patch.object(manifest_format, "duration", return_value=30):
        yield


def scanned_text(*roots, suffixes=(".py", ".md", ".json", ".sh", ".toml", ".yml", ".txt")):
    text = ""
    for root in roots:
        for path in sorted((REPO / root).rglob("*")):
            relative = path.relative_to(REPO).as_posix()
            if path.is_file() and path.suffix in suffixes and "__pycache__" not in relative:
                text += path.read_text()
    return text


@needs_forbidden_names
def test_no_forbidden_names():
    for root in ("src", "docs", "tests"):
        assert not FORBIDDEN_RE.search(scanned_text(root)), root


@needs_forbidden_names
def test_no_forbidden_names_in_tracked_files():
    """The whole tracked tree."""
    files = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True,
                           ).stdout.decode().split("\0")
    hits = [name for name in files if name and (REPO / name).is_file()
            and FORBIDDEN_RE.search((REPO / name).read_bytes().decode("utf-8", "replace"))]
    assert hits == []


def test_id_prefix_is_enforced(tmp_path, fixed_duration):
    path = write_demo(tmp_path, prefix="other-")
    settings = catalog.CatalogSettings(tmp_path / "catalog", PREFIX)
    with pytest.raises(ValueError, match="other-m1"):
        catalog.publish_manifest(settings, path, reviewed_by="Nick", write=True)
    assert not settings.catalog_dir.exists()


def test_id_prefix_itself_is_validated(tmp_path):
    for bad in ("", "demo", "Demo-", "-", "a b-"):
        with pytest.raises(ValueError, match="id prefix"):
            catalog.CatalogSettings(tmp_path, bad)


def test_publish_is_idempotent(tmp_path, fixed_duration):
    path = write_demo(tmp_path)
    settings = catalog.CatalogSettings(tmp_path / "catalog", PREFIX)
    first = catalog.publish_manifest(settings, path, reviewed_by="Nick", write=True)
    assert first["added"] == [f"{PREFIX}m1", f"{PREFIX}m1-a"]
    assert first["files_written"]
    before = (settings.catalog_dir / "catalog.json").read_bytes()
    second = catalog.publish_manifest(settings, path, reviewed_by="Nick", write=True)
    assert (second["added"], second["changed"], second["removed"]) == ([], [], [])
    assert second["files_written"] == [] and second["files_deleted"] == []
    assert (settings.catalog_dir / "catalog.json").read_bytes() == before


def test_publish_reports_a_change(tmp_path, fixed_duration):
    path = write_demo(tmp_path)
    settings = catalog.CatalogSettings(tmp_path / "catalog", PREFIX)
    catalog.publish_manifest(settings, path, reviewed_by="Nick", write=True)
    edited = json.loads(path.read_text())
    edited["meditations"][0]["metadata"]["suggestedTitle"] = "Renamed"
    path.write_text(json.dumps(edited))
    report = catalog.publish_manifest(settings, path, reviewed_by="Nick", write=True)
    assert report["changed"] == [f"{PREFIX}m1"] and report["added"] == [] and report["removed"] == []


def test_dry_run_writes_nothing(tmp_path, fixed_duration):
    path = write_demo(tmp_path)
    settings = catalog.CatalogSettings(tmp_path / "catalog", PREFIX)
    report = catalog.publish_manifest(settings, path, reviewed_by="Nick", write=False)
    assert report["written"] is False and report["added"]
    assert "catalog.json" in report["files_written"]
    assert not settings.catalog_dir.exists()


def test_cli_dry_run_is_the_default(tmp_path, fixed_duration, capsys):
    path = write_demo(tmp_path)
    catalog_dir = tmp_path / "catalog"
    argv = ["--catalog-dir", str(catalog_dir), "--id-prefix", PREFIX, "publish", str(path), "--reviewed-by", "Nick"]
    assert catalog.main(argv) == 0
    assert "Dry run only" in capsys.readouterr().out
    assert not catalog_dir.exists()
    assert catalog.main(argv + ["--write"]) == 0
    assert (catalog_dir / "catalog.json").exists()


def test_cli_requires_reviewed_by(tmp_path, capsys):
    with pytest.raises(SystemExit):
        catalog.main(["--catalog-dir", str(tmp_path), "--id-prefix", PREFIX, "publish", "m.json"])


def test_check_needs_a_base_url(tmp_path):
    with pytest.raises(ValueError, match="base_url"):
        catalog.check(catalog.CatalogSettings(tmp_path, PREFIX))


def test_catalog_name_must_match_the_prefix(tmp_path, fixed_duration):
    settings = catalog.CatalogSettings(tmp_path / "catalog", PREFIX)
    catalog.publish_manifest(settings, write_demo(tmp_path), reviewed_by="Nick", write=True)
    other = catalog.CatalogSettings(tmp_path / "catalog", "other-")
    with pytest.raises(ValueError, match="not a valid catalog"):
        catalog.read_catalog(other)
