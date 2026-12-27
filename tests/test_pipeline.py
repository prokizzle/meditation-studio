"""Offline checks. RUN_POSTGRES_TESTS=1 also starts/stops a disposable local PG cluster."""
import copy
import importlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import zlib
from unittest.mock import Mock, patch

from meditation_studio import publish
from meditation_studio.transcribe import build_segments

HERE = Path(__file__).resolve().parent
PACKAGE_DIR = HERE.parent / "src" / "meditation_studio"
# The catalog tables are defined by a migration in the goodparts-backend repository (see static_catalog.BACKEND_DIR).
CATALOG_SCHEMA = Path(os.environ.get("GOODPARTS_BACKEND_DIR") or HERE.parents[1] / "goodparts-backend") \
    / "supabase/migrations/20260913000002_example_awareness_catalog.sql"


def bundle():
    return {"course": {"id": "example-test", "title": "Test course"}, "author": "Test Teacher", "meditations": [{
        "id": "example-test-day-1", "metadata": {
            "suggestedTitle": "Teacher's practice \\ '); DROP TABLE chunks; --", "themes": ["awareness"],
        }, "sections": [{"id": "example-test-intro", "function": "intro", "audio": "001.mp3",
                         "transcript": "All right. Let's settle in."}],
    }]}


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

    def test_transcribe_rejects_none_words_instead_of_crashing(self):
        # result.words can come back None on an unexpected API response.
        # Passing None straight to build_segments would TypeError on
        # `for word in None`; transcribe.py must fail clearly instead.
        fake_client = Mock()
        fake_client.speech_to_text.convert.return_value = SimpleNamespace(words=None)
        fake_sdk = SimpleNamespace(ElevenLabs=Mock(return_value=fake_client))
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "audio.mp3"
            audio.write_bytes(b"fake")
            with patch.dict(sys.modules, {"elevenlabs": fake_sdk}):
                sys.modules.pop("meditation_studio.transcribe", None)
                transcribe = importlib.import_module("meditation_studio.transcribe")
                with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "fake"}), \
                     patch.object(sys, "argv", ["transcribe.py", str(audio)]), \
                     self.assertRaises(SystemExit) as ctx, \
                     patch("sys.stderr"):
                    transcribe.main()
        self.assertEqual(ctx.exception.code, 1)

    def test_tts_settings_reach_single_and_batch_and_failure_preserves_file(self):
        fake_sdk = SimpleNamespace(ElevenLabs=Mock(), VoiceSettings=lambda **kw: kw)
        with patch.dict(sys.modules, {"elevenlabs": fake_sdk}):
            sys.modules.pop("meditation_studio.tts", None)
            tts = importlib.import_module("meditation_studio.tts")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "001.mp3"
            sections = Path(tmp) / "sections.json"
            sections.write_text('[{"text": "All right."}]')
            client = Mock()
            client.text_to_speech.convert.return_value = [b"audio"]
            settings = {"stability": 0.2}
            tts.single_mode(client, "voice", "Welcome", str(output), settings)
            self.assertEqual(client.text_to_speech.convert.call_args.kwargs["voice_settings"], settings)
            tts.batch_mode(client, "voice", str(sections), tmp, settings)
            self.assertEqual(client.text_to_speech.convert.call_args.kwargs["voice_settings"], settings)
            def interrupted():
                yield b"partial"
                raise RuntimeError("connection lost")
            client.text_to_speech.convert.return_value = interrupted()
            with self.assertRaises(RuntimeError):
                tts.generate_speech(client, "Welcome", "voice", str(output))
            self.assertEqual(output.read_bytes(), b"audio")

    def test_tts_empty_text_is_rejected_not_routed_to_batch_mode(self):
        # `--text ""` is falsy, so a truthiness check on args.text sent it to
        # batch_mode with args.sections == None instead of honoring the
        # mutually exclusive --text mode explicitly chosen on the CLI.
        fake_sdk = SimpleNamespace(ElevenLabs=Mock(), VoiceSettings=lambda **kw: kw)
        with patch.dict(sys.modules, {"elevenlabs": fake_sdk}):
            sys.modules.pop("meditation_studio.tts", None)
            tts = importlib.import_module("meditation_studio.tts")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "001.mp3"
            with patch.object(sys, "argv", ["tts.py", "--voice", "Test Voice", "--text", "", "-o", str(output)]), \
                 self.assertRaises(SystemExit) as ctx, \
                 patch("sys.stderr"):
                tts.main()
            self.assertEqual(ctx.exception.code, 2)

    def test_redact_url_removes_credentials(self):
        # Test that redact_url never includes username, password, path, query
        urls_with_creds = [
            ("postgres://user:password@host.example.com/dbname", "postgres://host.example.com"),
            ("https://user:secret@api.example.com/path?key=value", "https://api.example.com"),
            ("postgresql://alice:p@ssw0rd@db.local:5432/mydb", "postgresql://db.local"),
            ("postgres://user@host/path", "postgres://host"),
        ]
        for url, expected in urls_with_creds:
            with self.subTest(url=url):
                self.assertEqual(publish.redact_url(url), expected)
                # Ensure no password in result
                self.assertNotIn("password", publish.redact_url(url))
                self.assertNotIn("secret", publish.redact_url(url))
                self.assertNotIn("p@ssw0rd", publish.redact_url(url))
                self.assertNotIn("alice", publish.redact_url(url))

    def test_redact_url_handles_invalid_urls(self):
        self.assertEqual(publish.redact_url(""), "<empty>")
        self.assertEqual(publish.redact_url("not-a-url"), "<invalid>")
        self.assertEqual(publish.redact_url("://missing-scheme"), "<invalid>")

    def test_database_url_parsing_failure_redacted(self):
        # Test with a DATABASE_URL that has invalid format (no scheme or netloc)
        with patch.dict(os.environ, {"DATABASE_URL": "not-a-url-format", "SUPABASE_SERVICE_ROLE_KEY": "fake"}):
            with self.assertRaisesRegex(ValueError, "Failed to parse DATABASE_URL"):
                publish.publish({}, {}, "https://example.supabase.co", "test")
            # Ensure the error message does not contain the raw URL
            try:
                publish.publish({}, {}, "https://example.supabase.co", "test")
            except ValueError as e:
                self.assertNotIn("not-a-url-format", str(e))

    def test_database_connection_failure_redacted(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgres://user:pass@db.example.com/dbname", "SUPABASE_SERVICE_ROLE_KEY": "fake"}), \
             patch.object(publish.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "psql")):
            with self.assertRaisesRegex(ValueError, "Database connection failed"):
                publish.publish({}, {}, "https://example.supabase.co", "test")
            # Ensure the error message does not contain credentials (username:password)
            try:
                publish.publish({}, {}, "https://example.supabase.co", "test")
            except ValueError as e:
                err_str = str(e)
                self.assertNotIn("user:pass", err_str)
                self.assertNotIn("user", err_str)
                self.assertNotIn("pass", err_str)
                # Should have redacted form with scheme and safe hostname
                self.assertIn("postgres://", err_str)
                self.assertIn("db.example.com", err_str)

    def test_sql_publish_failure_redacted(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            manifest = bundle()
            rows, uploads = publish.prepare(manifest, directory, "https://example.supabase.co", "example-content")

            with patch.dict(os.environ, {"DATABASE_URL": "postgres://admin:secretpass@db.prod.io/live", "SUPABASE_SERVICE_ROLE_KEY": "key"}), \
                 patch.object(publish, "request", return_value=b'[{"id":"example-content","public":false}]'), \
                 patch("meditation_studio.publish.subprocess.run") as mock_run:
                # First call (connection test) succeeds, second call (SQL) fails
                mock_run.side_effect = [None, subprocess.CalledProcessError(1, "psql")]
                with self.assertRaisesRegex(ValueError, "SQL publish failed"):
                    publish.publish(rows, uploads, "https://example.supabase.co", "example-content")
                # Verify credentials are redacted
                try:
                    mock_run.side_effect = [None, subprocess.CalledProcessError(1, "psql")]
                    publish.publish(rows, uploads, "https://example.supabase.co", "example-content")
                except ValueError as e:
                    err_str = str(e)
                    self.assertNotIn("admin:secretpass", err_str)
                    self.assertNotIn("secretpass", err_str)
                    self.assertNotIn("admin", err_str)
                    # Hostname is safe to include
                    self.assertIn("db.prod.io", err_str)

    def test_prepare_rejects_audio_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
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
                publish.prepare(with_audio("../private.mp3"), manifest_dir, "https://example.supabase.co", "example-content")

            with self.assertRaisesRegex(ValueError, "escapes manifest directory"):
                publish.prepare(with_audio(str(private)), manifest_dir, "https://example.supabase.co", "example-content")

            symlink = manifest_dir / "sneaky.mp3"
            symlink.symlink_to(private)
            with self.assertRaisesRegex(ValueError, "escapes manifest directory"):
                publish.prepare(with_audio("sneaky.mp3"), manifest_dir, "https://example.supabase.co", "example-content")

            nested = manifest_dir / "day-1"
            nested.mkdir()
            (nested / "001.mp3").write_bytes(b"test")
            rows, uploads = publish.prepare(with_audio("day-1/001.mp3"), manifest_dir, "https://example.supabase.co", "example-content")
            self.assertEqual(len(uploads), 1)
            self.assertEqual(rows["chunks"][0]["duration"], 3)

    def test_sql_for_targets_example_prefixed_catalog_tables(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            rows, _ = publish.prepare(bundle(), directory, "https://example.supabase.co", "example-content")
            sql = publish.sql_for(rows)
            for table in ("example_meditations", "example_chunks", "example_courses"):
                self.assertIn(f"public.{table}", sql)
            # Never the unprefixed BecomingOne tables.
            for unprefixed in ("public.meditations", "public.chunks", "public.courses"):
                self.assertNotIn(unprefixed, sql)

    # SAT-126: --live writes drafts. Listeners read published rows only; --promote publishes.
    def test_live_writes_drafts_and_never_sets_published_at(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            rows, _ = publish.prepare(bundle(), directory, "https://example.supabase.co", "example-content")
            for table in ("meditations", "chunks", "courses"):
                self.assertTrue(all(row["status"] == "draft" for row in rows[table]), table)
                # A rewrite of reviewed content is a new draft: the old reviewer no longer vouches for it.
                self.assertTrue(all("reviewed_by" in row and row["reviewed_by"] is None for row in rows[table]), table)
            self.assertNotIn("published_at", rows["courses"][0])
            self.assertNotIn("published_at", publish.sql_for(rows))

    def test_live_refuses_to_overwrite_published_content_unless_told(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            rows, _ = publish.prepare(bundle(), directory, "https://example.supabase.co", "example-content")
            guarded = publish.sql_for(rows)
            self.assertIn("example_live_content", guarded)
            self.assertIn("'example-test-day-1'", guarded)
            self.assertNotIn("example_live_content", publish.sql_for(rows, replace_published=True))

    def test_live_guard_locks_the_rows_it_checks_before_checking_them(self):
        # A --promote committing between the check and the upsert would be overwritten as a draft.
        # So the rows are locked first, table by table in status_sql's UPDATE order, by id.
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            rows, _ = publish.prepare(bundle(), directory, "https://example.supabase.co", "example-content")
            sql = publish.sql_for(rows)
            tables = ("chunks", "meditations", "talks", "courses", "course_sessions")
            # A table is locked by its own rows' ids only, so a table this bundle writes no row to
            # (a flat course has no talks or sessions) takes no lock.
            present = [t for t in tables if f"INSERT INTO public.example_{t} " in sql]
            self.assertEqual(present, ["chunks", "meditations", "courses"])
            locks = [sql.index(f"FROM public.example_{t} WHERE id IN (") for t in present]
            self.assertEqual(locks, sorted(locks))
            self.assertLess(locks[-1], sql.index("example_live_content"))
            self.assertEqual(sql.count("ORDER BY id FOR UPDATE"), len(present))
            update_order = [publish.status_sql(["example-test"], "draft", None).index(f"UPDATE public.example_{t}")
                            for t in tables]
            self.assertEqual(update_order, sorted(update_order))

    def test_promote_and_unpublish_sql(self):
        sql = publish.status_sql(["example-test"], "published", "Reviewer One and Reviewer Two")
        self.assertTrue(sql.startswith("BEGIN;") and sql.rstrip().endswith("COMMIT;"))
        # A course brings its meditations, and a meditation its chunks.
        self.assertIn("unnest(c.meditation_ids)", sql)
        self.assertIn("c.meditation_id IN (SELECT id FROM pg_temp._example_ids WHERE tbl = 'meditations')", sql)
        self.assertIn("example_unknown_id", sql)
        # The reviewer's name is data, never SQL.
        self.assertNotIn("Reviewer One and Reviewer Two", sql)
        self.assertIn("Reviewer One and Reviewer Two".encode().hex(), sql)
        self.assertIn("coalesce(published_at, now())", sql)
        draft = publish.status_sql(["example-test"], "draft", None)
        self.assertIn("status = 'draft', reviewed_by = NULL", draft)
        with self.assertRaisesRegex(ValueError, "reviewed-by"):
            publish.status_sql(["example-test"], "published", "  ")
        with self.assertRaises(ValueError):
            publish.status_sql(["../escape"], "published", "Nick")
        with self.assertRaisesRegex(ValueError, "at least one"):
            publish.status_sql([], "draft", None)

    def test_promote_cli_needs_a_reviewer_and_no_manifest(self):
        env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")}
        def run(*args):
            return subprocess.run([sys.executable, str(PACKAGE_DIR / "publish.py"), *args], capture_output=True, text=True, env=env)
        result = run("--promote", "example-test", "--url", "https://example.supabase.co")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--reviewed-by", result.stderr)
        result = run("manifest.json", "--promote", "example-test", "--reviewed-by", "Nick", "--url", "https://example.supabase.co")
        self.assertNotEqual(result.returncode, 0)
        result = run("--promote", "example-test", "--unpublish", "example-other", "--url", "https://example.supabase.co")
        self.assertNotEqual(result.returncode, 0)
        # Without --live it is a dry run that prints the SQL and touches nothing.
        result = run("--promote", "example-test", "--reviewed-by", "Nick", "--url", "https://example.supabase.co")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Dry run only", result.stdout)

    def test_chunk_built_meditation_duration_is_floored_at_ten_minutes(self):
        # SAT-143: chunks plus silences run at least 10:00; speech longer than that sets it, with
        # five seconds between each pair of chunks (SAT-142).
        self.assertEqual(publish.CHUNK_SESSION_FLOOR_SECONDS, 600)
        self.assertEqual(publish.MIN_FLOORED_CHUNKS, 2)
        self.assertEqual(publish.MIN_CHUNK_GAP_SECONDS, 5)
        # Review of #1225 (Nick, 2026-11-01): the closing bell's gap and ring, kept bell on or off.
        self.assertEqual(publish.CLOSING_BELL_RESERVE_SECONDS, 13)
        manifest = bundle()
        manifest["meditations"][0]["sections"].append({"id": "example-test-body", "function": "body",
            "audio": "002.mp3", "transcript": "Notice the breath."})
        for speech in (3, 700):
            with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=speech):
                directory = Path(tmp)
                (directory / "001.mp3").write_bytes(b"test")
                (directory / "002.mp3").write_bytes(b"test2")
                rows, _ = publish.prepare(manifest, directory, "https://example.supabase.co", "example-content")
                mid = rows["meditations"][0]["id"]
                own = [c["duration"] for c in rows["chunks"] if c["meditation_id"] == mid]
                expected = max(sum(own) + 5 * (len(own) - 1) + 13, 600)
                self.assertEqual(rows["meditations"][0]["duration"], expected, f"speech {speech}s")
                if speech == 700:
                    self.assertEqual(expected, 1418)

    def test_one_section_meditation_keeps_its_recorded_length(self):
        # SAT-143 review: Android adds silence only between chunks, so a lone chunk ends with its
        # speech. The catalog lists it at that length, as the app does (chunkFloor.ts).
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=240):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            rows, _ = publish.prepare(bundle(), directory, "https://example.supabase.co", "example-content")
            self.assertEqual(rows["meditations"][0]["duration"], 240)

    def test_manifest_mapping_validation_and_bucket_must_be_private(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            manifest = bundle()
            manifest["templates"] = [{"id": "example-rescue", "function": "body", "isRescue": True,
                "audio": "001.mp3", "transcript": "Come back."}]
            rows, uploads = publish.prepare(manifest, directory, "https://example.supabase.co", "example-content")
            # SAT-143: one section is never floored; it plays as recorded.
            self.assertEqual(rows["meditations"][0]["duration"], 3)
            self.assertEqual(rows["chunks"][1]["function"], "rescue")
            self.assertIsNone(rows["chunks"][1]["meditation_id"])
            self.assertEqual(len(uploads), 1)
            self.assertEqual(rows["courses"][0]["meditation_ids"], ["example-test-day-1"])
            self.assertEqual(publish.sql_for(rows), publish.sql_for(copy.deepcopy(rows)))
            # SAT-126 PR 2: rows name the private object; the app signs it before playing.
            for row in rows["chunks"]:
                self.assertRegex(row["audio_url"], r"^storage://example-content/example/[0-9a-f]{64}\.mp3$")
                self.assertNotIn("/object/public/", row["audio_url"])
            for answer, message in ((b'[{"id":"example-content","public":true}]', "public"),
                                    (b'[]', "migration")):
                with patch.dict(os.environ, {"DATABASE_URL": "postgres://localhost/test", "SUPABASE_SERVICE_ROLE_KEY": "fake"}), \
                     patch.object(publish.subprocess, "run"), \
                     patch.object(publish, "request", return_value=answer) as request:
                    # A public bucket would serve drafts to anyone; a missing one means the
                    # migration that creates it (with its read policy) has not run. Never create one.
                    with self.assertRaisesRegex(ValueError, message):
                        publish.publish(rows, uploads, "https://example.supabase.co", "example-content")
                    self.assertEqual(request.call_count, 1)
            manifest["templates"][0]["id"] = "example-test-intro"
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                publish.prepare(manifest, directory, "https://example.supabase.co", "example-content")
            with self.assertRaises(ValueError):
                publish.identifier("../escape")

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
    def test_duration_refuses_an_empty_or_unreadable_recording(self):
        # A talk or chunk row's duration must be positive: the app plays whole audio only with a
        # known length (sessionChunks), and example_talks.duration is checked > 0 (SAT-130, #1034).
        for reported in ("0\n", "-1\n", "nan\n", "inf\n"):
            with patch.object(publish.subprocess, "check_output", return_value=reported):
                with self.assertRaisesRegex(ValueError, "Invalid audio duration"):
                    publish.duration(Path("talk.mp3"))
        with patch.object(publish.subprocess, "check_output", return_value="0.4\n"):
            self.assertEqual(publish.duration(Path("talk.mp3")), 1)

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
            self.assertEqual(publish.duration(directory / "normalized.mp3"), 2)
            manifest = directory / "manifest.json"
            manifest.write_text(json.dumps(bundle()))
            result = subprocess.run([sys.executable, str(PACKAGE_DIR / "publish.py"), str(manifest), "--url", "https://example.supabase.co"], check=True, capture_output=True, text=True, env={k:v for k,v in os.environ.items() if k not in ("DATABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")})
            self.assertIn("Dry run only", result.stdout)
            segments.write_text('[{"startMs":"__import__(123)","endMs":2000}]')
            result = subprocess.run(["bash", str(PACKAGE_DIR / "scripts/audio-split.sh"), str(audio), str(segments), tmp], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            # The 3-second source cannot satisfy an endMs past its actual duration.
            segments.write_text('[{"startMs":0,"endMs":10000}]')
            result = subprocess.run(["bash", str(PACKAGE_DIR / "scripts/audio-split.sh"), str(audio), str(segments), tmp], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"durationMs", result.stderr)

    @unittest.skipUnless(os.environ.get("RUN_POSTGRES_TESTS") == "1", "set RUN_POSTGRES_TESTS=1 for disposable PostgreSQL check")
    @unittest.skipUnless(CATALOG_SCHEMA.is_file(), "goodparts-backend checkout not found (set GOODPARTS_BACKEND_DIR)")
    def test_transaction_retry_update_and_rollback_on_real_schema(self):
        with tempfile.TemporaryDirectory(prefix="example-pg-") as tmp:
            directory = Path(tmp)
            data = directory / "db"
            subprocess.run(["initdb", "-D", str(data), "-A", "trust", "--no-locale"], check=True, capture_output=True)
            subprocess.run(["pg_ctl", "-D", str(data), "-l", str(directory / "postgres.log"), "-o", f"-k {tmp} -c listen_addresses=''", "-w", "start"], check=True, capture_output=True)
            try:
                def sql(text, check=True):
                    return subprocess.run(["psql", "-X", "-h", tmp, "-d", "postgres", "-At", "-v", "ON_ERROR_STOP=1"], input=text, text=True, check=check, capture_output=True)
                schema = CATALOG_SCHEMA.read_text()
                sql(schema.split('-- Per-user tables.')[0].rsplit('-- ---------------------------------------------------------------------------', 1)[0])
                # SAT-126's status and reviewed_by columns (the rest of that migration needs Supabase's
                # auth and private schemas; the Supabase stack check covers it).
                sql("".join(f"alter table {t} add column status text not null default 'draft' check (status in ('draft','published')), add column reviewed_by text;"
                            for t in ("example_meditations", "example_chunks", "example_courses")))
                # SAT-124's tenant, source and chunk tag columns (checks and rules: the Supabase stack check).
                sql("".join(f"alter table {t} add column tenant text not null default 'example';"
                            for t in ("example_meditations", "example_chunks", "example_courses"))
                    + "alter table example_meditations add column source text not null default 'recorded';"
                    + "alter table example_chunks add column source text not null default 'recorded', "
                      "add column phase text, add column themes text[] not null default '{}', "
                      "add column depth text not null default 'standard', add column wrap_group text, "
                      "add column wrap_role text, add column stretchable boolean not null default false, "
                      "add column course_only boolean not null default false, add column health_flag text;")
                # SAT-130's talks and course sessions (rules and policies: the Supabase stack check).
                sql("create table example_talks (id text primary key, title text not null, author text, "
                    "duration integer, audio_url text not null, cover_asset text, "
                    "source text not null default 'recorded', status text not null default 'draft', "
                    "reviewed_by text, tenant text not null default 'example');"
                    "create table example_course_sessions (id text primary key, "
                    "course_id text not null references example_courses (id) on delete cascade, "
                    "order_index integer not null, title text not null, description text not null default '', "
                    "talk_id text references example_talks (id), "
                    "meditation_id text not null references example_meditations (id), notice text not null, cover_asset text, "
                    "status text not null default 'draft', reviewed_by text, tenant text not null default 'example', "
                    "unique (course_id, order_index) deferrable initially deferred);")
                (directory / "001.mp3").write_bytes(b"test")
                with patch.object(publish, "duration", return_value=3):
                    rows, _ = publish.prepare(bundle(), directory, "https://example.supabase.co", "example-content")
                sql(publish.sql_for(rows))
                sql(publish.sql_for(rows))
                self.assertEqual(sql("select count(*) from example_meditations;").stdout.strip(), "1")
                self.assertEqual(sql("select title from example_meditations;").stdout.strip(), bundle()["meditations"][0]["metadata"]["suggestedTitle"])
                # Existing chunks must disappear when this meditation's section list changes.
                rows["chunks"][0]["id"] = "example-replacement"
                sql(publish.sql_for(rows))
                self.assertEqual(sql("select id from example_chunks;").stdout.strip(), "example-replacement")
                # A failure after meditation/chunk writes must roll the whole bundle back.
                rows["meditations"][0]["title"] = "Should roll back"
                rows["courses"][0]["title"] = None
                self.assertNotEqual(sql(publish.sql_for(rows), check=False).returncode, 0)
                self.assertNotEqual(sql("select title from example_meditations;").stdout.strip(), "Should roll back")
                # SAT-130: the same course as sessions (talk, then meditation), then flat again.
                (directory / "002.mp3").write_bytes(b"two")
                (directory / "talks").mkdir()
                (directory / "talks/talk-1.mp3").write_bytes(b"talk")
                (directory / "art").mkdir()
                for i, name in enumerate(("course", "talk-1", "s1")):
                    (directory / f"art/{name}.png").write_bytes(png(1024, 1024, i))
                with patch.object(publish, "duration", return_value=3):
                    rows, _ = publish.prepare(sessioned(), directory, "https://example.supabase.co", "example-content")
                sql(publish.sql_for(rows))
                sql(publish.sql_for(rows))
                self.assertEqual(sql("select string_agg(id || ':' || coalesce(talk_id, '-'), ',' order by order_index) "
                                     "from example_course_sessions;").stdout.strip(),
                                 "example-test-s1:example-test-talk-1,example-test-s2:-")
                # The talk is in example_talks, never among the meditations a shipped build lists.
                self.assertEqual(sql("select count(*) from example_talks where id = 'example-test-talk-1' and audio_url like 'storage://%';").stdout.strip(), "1")
                self.assertEqual(sql("select count(*) from example_meditations where id = 'example-test-talk-1';").stdout.strip(), "0")
                self.assertEqual(sql("select meditation_ids from example_courses;").stdout.strip(),
                                 "{example-test-med-1,example-test-med-2}")
                course_cover = sql("select cover_asset from example_courses where id = 'example-test';").stdout.strip()
                self.assertRegex(course_cover, r"\.png$")
                # A cover set on a meditation (by an earlier manifest, or by hand) survives a republish
                # whose manifest names none, and so does the course's.
                sql("update example_meditations set cover_asset = 'storage://example-content/example/kept.png' where id = 'example-test-day-1';")
                with patch.object(publish, "duration", return_value=3):
                    flat, _ = publish.prepare(bundle(), directory, "https://example.supabase.co", "example-content")
                sql(publish.sql_for(flat))
                self.assertEqual(sql("select count(*) from example_course_sessions;").stdout.strip(), "0")
                self.assertEqual(sql("select cover_asset from example_meditations where id = 'example-test-day-1';").stdout.strip(),
                                 "storage://example-content/example/kept.png")
                self.assertEqual(sql("select cover_asset from example_courses where id = 'example-test';").stdout.strip(), course_cover)
            finally:
                subprocess.run(["pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop"], check=True, capture_output=True)

    def test_pg_env_parses_uri_into_discrete_libpq_vars(self):
        env = publish.pg_env("postgres://alice:p@ssw0rd@db.example.com:6543/mydb?sslmode=require")
        self.assertEqual(env, {
            "PGHOST": "db.example.com", "PGPORT": "6543", "PGUSER": "alice",
            "PGPASSWORD": "p@ssw0rd", "PGDATABASE": "mydb", "PGSSLMODE": "require",
        })

    def test_pg_env_rejects_uri_with_no_database_path(self):
        # No database path means psql falls back to its own default database
        # (typically the connecting user name), silently targeting the wrong
        # database rather than failing. pg_env must require a nonempty,
        # decoded database path and never leak the raw URL in the error.
        with self.assertRaisesRegex(ValueError, "missing a database"):
            publish.pg_env("postgres://alice:secret@db.example.com:6543/")
        try:
            publish.pg_env("postgres://alice:secret@db.example.com:6543/")
        except ValueError as e:
            self.assertNotIn("secret", str(e))
            self.assertNotIn("alice", str(e))
            self.assertIn("postgres://db.example.com", str(e))

    def test_publish_child_env_never_carries_the_connection_uri(self):
        """Pins the regression where PGDATABASE was set to the full DATABASE_URL again."""
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            manifest = bundle()
            rows, uploads = publish.prepare(manifest, directory, "https://example.supabase.co", "example-content")
            captured_envs = []

            def fake_run(*args, **kwargs):
                captured_envs.append(kwargs["env"])
                return SimpleNamespace(returncode=0)

            with patch.dict(os.environ, {
                "DATABASE_URL": "postgres://alice:secret@db.example.com:6543/mydb",
                "SUPABASE_SERVICE_ROLE_KEY": "fake",
            }), \
                 patch.object(publish, "request", return_value=b'[{"id":"example-content","public":false}]'), \
                 patch.object(publish.subprocess, "run", side_effect=fake_run):
                publish.publish(rows, uploads, "https://example.supabase.co", "example-content")

            self.assertTrue(captured_envs)
            for env in captured_envs:
                self.assertEqual(env["PGDATABASE"], "mydb")
                self.assertEqual(env["PGHOST"], "db.example.com")
                self.assertEqual(env["PGPORT"], "6543")
                self.assertEqual(env["PGUSER"], "alice")
                self.assertEqual(env["PGPASSWORD"], "secret")
                self.assertNotIn("DATABASE_URL", env)
                for name, value in env.items():
                    if name.startswith("PG"):
                        self.assertNotIn("postgres://", value)

    def test_redact_url_never_leaks_userinfo_when_hostname_is_missing(self):
        # postgres://user:password@ parses with a nonempty netloc but no hostname.
        self.assertEqual(publish.redact_url("postgres://user:password@"), "postgres://<invalid host>")
        self.assertNotIn("password", publish.redact_url("postgres://user:password@"))
        self.assertNotIn("user", publish.redact_url("postgres://user:password@"))
        self.assertEqual(publish.redact_url("postgres://user@"), "postgres://<invalid host>")
        self.assertNotIn("user", publish.redact_url("postgres://user@"))


class ChunkTagTest(unittest.TestCase):
    """SAT-124: Studio's chunk tags reach the catalog columns, and bad values stop before upload."""

    def prepare(self, manifest):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            (directory / "002.mp3").write_bytes(b"test2")
            return publish.prepare(manifest, directory, "https://example.supabase.co", "example-content")[0]

    def wrapped(self):
        manifest = bundle()
        sections = []
        for i, (role, depth) in enumerate([("check_in", "standard"), ("permission", "standard"),
                                           ("deeper", "deeper"), ("grounding", "standard")]):
            sections.append({"id": f"example-test-w{i}", "function": "body", "audio": "001.mp3",
                             "transcript": "Synthetic.", "depth": depth, "wrapGroup": "w1", "wrapRole": role})
        manifest["meditations"][0]["sections"] = sections
        return manifest

    def test_untagged_sections_take_the_defaults(self):
        rows = self.prepare(bundle())
        chunk = rows["chunks"][0]
        self.assertEqual({k: chunk[k] for k in ("tenant", "source", "phase", "themes", "depth", "wrap_group",
                                                "wrap_role", "stretchable", "course_only", "health_flag")},
                         {"tenant": "example", "source": "recorded", "phase": None, "themes": [], "depth": "standard",
                          "wrap_group": None, "wrap_role": None, "stretchable": False, "course_only": False,
                          "health_flag": None})
        self.assertEqual(rows["meditations"][0]["tenant"], "example")
        self.assertEqual(rows["meditations"][0]["source"], "recorded")
        self.assertEqual(rows["courses"][0]["tenant"], "example")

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

    def test_manifest_level_source_and_tenant(self):
        manifest = bundle()
        manifest["tenant"] = "example"
        manifest["source"] = "ai_voice"
        rows = self.prepare(manifest)
        self.assertEqual(rows["chunks"][0]["source"], "ai_voice")
        self.assertEqual(rows["meditations"][0]["source"], "ai_voice")

    def second_meditation(self, **fields):
        return {"id": "example-test-day-2", "metadata": {"suggestedTitle": "Second practice"},
                "sections": [{"id": "example-test-day-2-body", "function": "body", "audio": "002.mp3",
                              "transcript": "Synthetic."}], **fields}

    def test_a_meditation_source_overrides_the_bundle_default(self):
        manifest = bundle()
        del manifest["course"]
        manifest["meditations"][0]["source"] = "ai_voice"
        manifest["meditations"].append(self.second_meditation())
        rows = self.prepare(manifest)
        self.assertEqual({m["id"]: m["source"] for m in rows["meditations"]},
                         {"example-test-day-1": "ai_voice", "example-test-day-2": "recorded"})
        # A meditation's untagged sections take its source, not the bundle's.
        self.assertEqual({c["id"]: c["source"] for c in rows["chunks"]},
                         {"example-test-intro": "ai_voice", "example-test-day-2-body": "recorded"})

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
        manifest["templates"] = [{"id": "example-test-tpl", "function": "body", "audio": "002.mp3",
                                  "transcript": "Synthetic.", "depth": "deeper", "wrapGroup": "w1", "wrapRole": "deeper"}]
        with self.assertRaisesRegex(ValueError, "template"):
            self.prepare(manifest)

    def test_tenant_and_mixed_sources(self):
        manifest = bundle()
        manifest["tenant"] = "Other Teacher"
        with self.assertRaisesRegex(ValueError, "tenant"):
            self.prepare(manifest)
        manifest = bundle()
        manifest["meditations"][0]["sections"].append({"id": "example-test-ai", "function": "body", "audio": "002.mp3",
                                                       "transcript": "Synthetic.", "source": "ai_voice"})
        with self.assertRaisesRegex(ValueError, "mix"):
            self.prepare(manifest)


def png(width, height, shade=0x80):
    """A real PNG of the given size, one grey shade throughout (shades keep test files distinct)."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes([shade]) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def sessioned():
    """Studio's course shape (SAT-130), synthetic: a talk then a meditation, and a bonus meditation alone."""
    def meditation(n):
        return {"id": f"example-test-med-{n}", "metadata": {"suggestedTitle": f"Practice {n}"},
                "sections": [{"id": f"example-test-med-{n}-body", "function": "body", "audio": "001.mp3",
                              "transcript": "Synthetic."},
                             {"id": f"example-test-med-{n}-end", "function": "closing", "audio": "002.mp3",
                              "transcript": "Synthetic.", "groundingEnd": True}]}
    return {
        "course": {"id": "example-test", "title": "Test course", "description": "Synthetic.", "cover": "art/course.png"},
        "author": "Test Teacher",
        "meditations": [meditation(1), meditation(2)],
        "sessions": [
            {"order": 1, "id": "example-test-s1", "title": "Session one", "description": "Begin.",
             "talk": {"id": "example-test-talk-1", "title": "Talk one", "audio": "talks/talk-1.mp3",
                      "cover": "art/talk-1.png"},
             "meditationId": "example-test-med-1", "notice": "A synthetic notice.", "cover": "art/s1.png"},
            {"order": 2, "id": "example-test-s2", "title": "Bonus", "meditationId": "example-test-med-2",
             "notice": "A synthetic notice."},
        ],
    }


class SessionTest(unittest.TestCase):
    """SAT-130: a course of sessions (talk played whole, then meditation), whole-audio talks and cover art."""

    def prepare(self, manifest, files=None):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=7):
            directory = Path(tmp)
            defaults = {"001.mp3": b"one", "002.mp3": b"two", "talks/talk-1.mp3": b"talk",
                        "art/course.png": png(1024, 1024, 0x10), "art/talk-1.png": png(1024, 1024, 0x20),
                        "art/s1.png": png(1024, 1024, 0x30)}
            for name, data in {**defaults, **(files or {})}.items():
                (directory / name).parent.mkdir(parents=True, exist_ok=True)
                (directory / name).write_bytes(data)
            return publish.prepare(manifest, directory, "https://example.supabase.co", "example-content")

    def fails(self, manifest, message, files=None):
        with self.assertRaisesRegex(ValueError, message):
            self.prepare(manifest, files)

    def test_sessions_map_to_session_rows_and_the_talk_to_a_whole_audio_talk_row(self):
        rows, uploads = self.prepare(sessioned())
        s1, s2 = rows["sessions"]
        self.assertEqual({k: s1[k] for k in ("id", "course_id", "order_index", "title", "description",
                                             "talk_id", "meditation_id", "notice", "status",
                                             "reviewed_by", "tenant")},
                         {"id": "example-test-s1", "course_id": "example-test", "order_index": 1,
                          "title": "Session one", "description": "Begin.", "talk_id": "example-test-talk-1",
                          "meditation_id": "example-test-med-1", "notice": "A synthetic notice.", "status": "draft",
                          "reviewed_by": None, "tenant": "example"})
        self.assertRegex(s1["cover_asset"], r"^storage://example-content/example/[0-9a-f]{64}\.png$")
        self.assertEqual((s2["talk_id"], s2["cover_asset"], s2["description"]), (None, None, ""))
        [talk] = rows["talks"]
        self.assertEqual((talk["id"], talk["duration"], talk["title"], talk["source"], talk["status"], talk["tenant"]),
                         ("example-test-talk-1", 7, "Talk one", "recorded", "draft", "example"))
        self.assertRegex(talk["audio_url"], r"^storage://example-content/example/[0-9a-f]{64}\.mp3$")
        self.assertRegex(talk["cover_asset"], r"\.png$")
        self.assertFalse([c for c in rows["chunks"] if c["meditation_id"] == "example-test-talk-1"])
        # A talk is never a meditation row: shipped builds list every meditation and would show it alone.
        self.assertEqual([m["id"] for m in rows["meditations"]], ["example-test-med-1", "example-test-med-2"])
        # Shipped builds read meditation_ids alone and play every id as a lesson: meditations only.
        self.assertEqual(rows["courses"][0]["meditation_ids"], ["example-test-med-1", "example-test-med-2"])
        self.assertRegex(rows["courses"][0]["cover_asset"], r"\.png$")
        self.assertEqual(sorted(k.rsplit(".", 1)[1] for k in uploads), ["mp3", "mp3", "mp3", "png", "png", "png"])
        # jsonb_populate_recordset takes its column list from the first row: every row has the same keys.
        for table in ("meditations", "talks", "chunks", "courses", "sessions"):
            self.assertEqual(len({tuple(sorted(row)) for row in rows[table]}), 1, table)

    def test_sessions_are_ordered_by_their_order_not_by_manifest_position(self):
        manifest = sessioned()
        manifest["sessions"].reverse()
        rows, _ = self.prepare(manifest)
        self.assertEqual(rows["courses"][0]["meditation_ids"], ["example-test-med-1", "example-test-med-2"])

    def test_a_flat_course_has_no_sessions_and_keeps_every_meditation(self):
        rows, _ = self.prepare(bundle(), {"001.mp3": b"test"})
        self.assertEqual(rows["sessions"], [])
        self.assertEqual(rows["courses"][0]["meditation_ids"], ["example-test-day-1"])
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
        m = sessioned(); m["sessions"][1]["meditationId"] = "example-test-elsewhere"; cases.append((m, "not a meditation"))
        m = sessioned(); m["sessions"][1]["meditationId"] = "example-test-med-1"; cases.append((m, "more than one session"))
        m = sessioned(); m["sessions"][1]["meditationId"] = "example-test-talk-1"; cases.append((m, "not a meditation"))
        m = sessioned(); del m["sessions"][1]; cases.append((m, "in no session"))
        m = sessioned(); del m["sessions"][1]["notice"]; cases.append((m, "notice"))
        m = sessioned(); m["sessions"][1]["notice"] = "  "; cases.append((m, "notice"))
        m = sessioned(); m["sessions"][1]["title"] = ""; cases.append((m, "title"))
        m = sessioned(); m["sessions"][1]["id"] = "example-test-med-1"; cases.append((m, "Duplicate"))
        m = sessioned(); m["sessions"][0]["talk"]["id"] = "example-test-med-2"; cases.append((m, "Duplicate"))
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
        self.fails({"course": {"id": "example-test", "title": "Empty"}}, "meditations, talks or templates")

    def test_sql_writes_sessions_and_removes_the_course_sessions_it_no_longer_lists(self):
        rows, _ = self.prepare(sessioned())
        sql = publish.sql_for(rows)
        self.assertIn("INSERT INTO public.example_course_sessions", sql)
        # Upserted after the courses and meditations they reference (immediate foreign keys).
        self.assertLess(sql.index("INSERT INTO public.example_courses"), sql.index("INSERT INTO public.example_course_sessions"))
        self.assertIn("DELETE FROM public.example_course_sessions WHERE course_id IN", sql)
        self.assertIn("'example-test-s1'", sql)
        self.assertIn("'example-test-talk-1'", sql)
        # A course republished flat drops the sessions it had.
        flat, _ = self.prepare(bundle(), {"001.mp3": b"test"})
        self.assertIn("DELETE FROM public.example_course_sessions WHERE course_id IN", publish.sql_for(flat))
        self.assertNotIn("INSERT INTO public.example_course_sessions", publish.sql_for(flat))

    def test_promoting_a_course_brings_its_sessions_and_their_talks(self):
        sql = publish.status_sql(["example-test"], "published", "Nick")
        self.assertIn("SELECT 'sessions', s.id FROM public.example_course_sessions s", sql)
        self.assertIn("SELECT 'talks', s.talk_id FROM public.example_course_sessions s", sql)
        self.assertIn("UPDATE public.example_course_sessions SET status = 'published'", sql)
        self.assertIn("UPDATE public.example_talks SET status = 'published'", sql)
        self.assertIn("NOT EXISTS (SELECT 1 FROM public.example_course_sessions x WHERE x.id = i.id)", sql)
        self.assertIn("NOT EXISTS (SELECT 1 FROM public.example_talks x WHERE x.id = i.id)", sql)

    def test_a_session_id_is_refused_before_the_course_expansion(self):
        # A session moves with its course; promoted alone it could never commit (its course stays a draft).
        for status, reviewer in (("published", "Nick"), ("draft", None)):
            sql = publish.status_sql(["example-test-s1"], status, reviewer)
            refusal = sql.index("example_session_id")
            self.assertIn("promote or unpublish its course", sql)
            self.assertLess(refusal, sql.index("INSERT INTO pg_temp._example_ids"))

    def test_a_meditation_may_name_its_cover_and_a_republish_never_blanks_one(self):
        manifest = sessioned()
        manifest["meditations"][0]["cover"] = "art/s1.png"
        rows, _ = self.prepare(manifest)
        self.assertRegex(rows["meditations"][0]["cover_asset"], r"\.png$")
        self.assertIsNone(rows["meditations"][1]["cover_asset"])
        sql = publish.sql_for(rows)
        for table in ("example_meditations", "example_talks", "example_courses", "example_course_sessions"):
            self.assertIn(f"cover_asset = coalesce(EXCLUDED.cover_asset, public.{table}.cover_asset)", sql)
        self.assertNotIn("cover_asset = EXCLUDED.cover_asset", sql)

    def test_each_table_is_promoted_and_unpublished_by_its_own_ids_only(self):
        # Sentry on #1033: ids are unique per table, so an unscoped "WHERE id IN (...)" would move a
        # chunk, meditation, talk, course or session that merely shares an id with the one named.
        for status, reviewer in (("published", "Nick"), ("draft", None)):
            sql = publish.status_sql(["example-test"], status, reviewer)
            for key, table in publish.EXAMPLE_TABLES.items():
                self.assertRegex(sql, rf"UPDATE public\.{table} SET [^;]* WHERE id IN "
                                      rf"\(SELECT id FROM pg_temp\._example_ids WHERE tbl = '{key}'\);")
            self.assertNotIn("WHERE id IN (SELECT id FROM pg_temp._example_ids);", sql)
            self.assertIn("example_ambiguous_id", sql)
            self.assertLess(sql.index("example_ambiguous_id"), sql.index("INSERT INTO pg_temp._example_ids"))
        sql = publish.status_sql(["example-test"], "published", "Nick")
        # Each expansion follows its own table: a course's meditations, a course's sessions, a
        # session's talk, a meditation's chunks.
        self.assertIn("SELECT 'meditations', unnest(c.meditation_ids) FROM public.example_courses c "
                      "WHERE c.id IN (SELECT id FROM pg_temp._example_ids WHERE tbl = 'courses')", sql)
        self.assertIn("SELECT 'sessions', s.id FROM public.example_course_sessions s "
                      "WHERE s.course_id IN (SELECT id FROM pg_temp._example_ids WHERE tbl = 'courses')", sql)
        self.assertIn("SELECT 'talks', s.talk_id FROM public.example_course_sessions s "
                      "WHERE s.id IN (SELECT id FROM pg_temp._example_ids WHERE tbl = 'sessions')", sql)
        self.assertIn("SELECT 'chunks', c.id FROM public.example_chunks c "
                      "WHERE c.meditation_id IN (SELECT id FROM pg_temp._example_ids WHERE tbl = 'meditations')", sql)

    def test_publish_locks_and_checks_each_table_by_its_own_ids_only(self):
        rows, _ = self.prepare(sessioned())
        sql = publish.sql_for(rows)
        self.assertIn("SELECT 1 FROM public.example_talks WHERE id IN ('example-test-talk-1') ORDER BY id FOR UPDATE;", sql)
        self.assertIn("SELECT 1 FROM public.example_courses WHERE id IN ('example-test') ORDER BY id FOR UPDATE;", sql)
        self.assertIn("SELECT 1 FROM public.example_talks WHERE status = 'published' AND id IN ('example-test-talk-1')", sql)
        self.assertNotIn("example_talks WHERE id IN ('example-test-med-1'", sql)

    def test_one_id_for_two_entities_of_a_manifest_is_refused(self):
        manifest = sessioned()
        manifest["sessions"][0]["talk"]["id"] = "example-test-med-2"
        self.fails(manifest, "Duplicate ID: example-test-med-2")
        manifest = sessioned()
        manifest["sessions"][1]["id"] = "example-test-talk-1"
        self.fails(manifest, "Duplicate ID: example-test-talk-1")

    def test_a_meditation_or_talk_without_an_author_is_refused(self):
        # No built-in author: a manifest names one, at the top level or per meditation and talk.
        manifest = sessioned()
        del manifest["author"]
        manifest["meditations"][0]["author"] = "Test Teacher"
        manifest["meditations"][1]["author"] = "Test Teacher"
        self.fails(manifest, "Expected nonempty author for example-test-talk-1")
        manifest["sessions"][0]["talk"]["author"] = "Test Teacher"
        del manifest["meditations"][1]["author"]
        self.fails(manifest, "Expected nonempty author for example-test-med-2")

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

    def test_a_talk_its_course_no_longer_plays_is_removed_unless_another_session_holds_it(self):
        # Sentry on #1033: replacing or dropping a session's talk left the old example_talks row,
        # still published and readable. The talks this bundle's courses referenced before the write
        # are captured first, and after the session cleanup each one no manifest row and no session
        # of any course still names is deleted, as an obsolete session is.
        rows, _ = self.prepare(sessioned())
        for replace in (False, True):
            sql = publish.sql_for(rows, replace_published=replace)
            capture = sql.index("CREATE TEMP TABLE _example_old_talks ON COMMIT DROP AS SELECT s.talk_id "
                                "FROM public.example_course_sessions s WHERE s.course_id IN ('example-test') "
                                "AND s.talk_id IS NOT NULL;")
            self.assertLess(capture, sql.index("INSERT INTO public.example_course_sessions"))
            cleanup = sql.index("DELETE FROM public.example_talks t WHERE t.id IN (SELECT talk_id FROM pg_temp._example_old_talks)")
            self.assertLess(sql.index("DELETE FROM public.example_course_sessions WHERE course_id IN"), cleanup)
            statement = sql[cleanup:sql.index(";", cleanup)]
            self.assertIn("t.id NOT IN (SELECT id FROM jsonb_populate_recordset(NULL::public.example_talks", statement)
            self.assertIn("NOT EXISTS (SELECT 1 FROM public.example_course_sessions s WHERE s.talk_id = t.id)", statement)
        # A bundle with no course replaces no session list, so it removes no talk.
        flat = {**rows, "courses": [], "sessions": [], "talks": []}
        self.assertNotIn("_example_old_talks", publish.sql_for(flat))

    def test_live_upload_sends_cover_art_as_png(self):
        rows, uploads = self.prepare(sessioned())
        # prepare's temporary directory is gone; publish reads each file, so stand in for it.
        uploads = {name: Mock(read_bytes=Mock(return_value=b"x")) for name in uploads}
        with patch.dict(os.environ, {"DATABASE_URL": "postgres://localhost/test", "SUPABASE_SERVICE_ROLE_KEY": "fake"}), \
             patch.object(publish.subprocess, "run"), \
             patch.object(publish, "request", return_value=b'[{"id":"example-content","public":false}]') as request:
            publish.publish(rows, uploads, "https://example.supabase.co", "example-content")
        types = {call.args[0].rsplit(".", 1)[1]: call.args[4] for call in request.call_args_list[1:]}
        self.assertEqual(types, {"mp3": "audio/mpeg", "png": "image/png"})


if __name__ == "__main__":
    unittest.main()
