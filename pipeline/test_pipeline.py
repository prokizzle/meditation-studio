"""Offline checks. RUN_POSTGRES_TESTS=1 also starts/stops a disposable local PG cluster."""
import copy
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import publish
from transcribe import build_segments

HERE = Path(__file__).resolve().parent


def bundle():
    return {"course": {"id": "example-test", "title": "Test course"}, "meditations": [{
        "id": "example-test-day-1", "metadata": {
            "suggestedTitle": "the teacher's practice \\ '); DROP TABLE chunks; --", "themes": ["awareness"],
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
                sys.modules.pop("transcribe", None)
                transcribe = importlib.import_module("transcribe")
                with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "fake"}), \
                     patch.object(sys, "argv", ["transcribe.py", str(audio)]), \
                     self.assertRaises(SystemExit) as ctx, \
                     patch("sys.stderr"):
                    transcribe.main()
        self.assertEqual(ctx.exception.code, 1)

    def test_tts_settings_reach_single_and_batch_and_failure_preserves_file(self):
        fake_sdk = SimpleNamespace(ElevenLabs=Mock(), VoiceSettings=lambda **kw: kw)
        with patch.dict(sys.modules, {"elevenlabs": fake_sdk}):
            sys.modules.pop("tts", None)
            tts = importlib.import_module("tts")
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
            sys.modules.pop("tts", None)
            tts = importlib.import_module("tts")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "001.mp3"
            with patch.object(sys, "argv", ["tts.py", "--voice", "Example Teacher", "--text", "", "-o", str(output)]), \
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
                 patch("publish.subprocess.run") as mock_run:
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
            locks = [sql.index(f"FROM public.example_{t} WHERE id IN (") for t in ("chunks", "meditations", "courses")]
            self.assertEqual(locks, sorted(locks))
            self.assertLess(locks[-1], sql.index("example_live_content"))
            self.assertEqual(sql.count("ORDER BY id FOR UPDATE"), 3)
            update_order = [publish.status_sql(["example-test"], "draft", None).index(f"UPDATE public.example_{t}")
                            for t in ("chunks", "meditations", "courses")]
            self.assertEqual(update_order, sorted(update_order))

    def test_promote_and_unpublish_sql(self):
        sql = publish.status_sql(["example-test"], "published", "Nick and Reviewer")
        self.assertTrue(sql.startswith("BEGIN;") and sql.rstrip().endswith("COMMIT;"))
        # A course brings its meditations, and a meditation its chunks.
        self.assertIn("unnest(c.meditation_ids)", sql)
        self.assertIn("c.meditation_id IN (SELECT id FROM pg_temp._example_ids)", sql)
        self.assertIn("example_unknown_id", sql)
        # The reviewer's name is data, never SQL.
        self.assertNotIn("Nick and Reviewer", sql)
        self.assertIn("Nick and Reviewer".encode().hex(), sql)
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
            return subprocess.run([sys.executable, str(HERE / "publish.py"), *args], capture_output=True, text=True, env=env)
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

    def test_manifest_mapping_validation_and_bucket_must_be_private(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publish, "duration", return_value=3):
            directory = Path(tmp)
            (directory / "001.mp3").write_bytes(b"test")
            manifest = bundle()
            manifest["templates"] = [{"id": "example-rescue", "function": "body", "isRescue": True,
                "audio": "001.mp3", "transcript": "Come back."}]
            rows, uploads = publish.prepare(manifest, directory, "https://example.supabase.co", "example-content")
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
    def test_real_audio_and_offline_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            audio = directory / "source.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=3", str(audio)], check=True)
            segments = directory / "segments.json"
            segments.write_text('[{"startMs":0,"endMs":2000}]')
            subprocess.run(["bash", str(HERE / "scripts/audio-split.sh"), str(audio), str(segments), tmp], check=True, capture_output=True)
            subprocess.run(["bash", str(HERE / "scripts/audio-normalize.sh"), str(directory / "001.mp3"), str(directory / "normalized.mp3")], check=True, capture_output=True)
            self.assertEqual(publish.duration(directory / "normalized.mp3"), 2)
            manifest = directory / "manifest.json"
            manifest.write_text(json.dumps(bundle()))
            result = subprocess.run([sys.executable, str(HERE / "publish.py"), str(manifest), "--url", "https://example.supabase.co"], check=True, capture_output=True, text=True, env={k:v for k,v in os.environ.items() if k not in ("DATABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")})
            self.assertIn("Dry run only", result.stdout)
            segments.write_text('[{"startMs":"__import__(123)","endMs":2000}]')
            result = subprocess.run(["bash", str(HERE / "scripts/audio-split.sh"), str(audio), str(segments), tmp], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            # The 3-second source cannot satisfy an endMs past its actual duration.
            segments.write_text('[{"startMs":0,"endMs":10000}]')
            result = subprocess.run(["bash", str(HERE / "scripts/audio-split.sh"), str(audio), str(segments), tmp], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"durationMs", result.stderr)

    @unittest.skipUnless(os.environ.get("RUN_POSTGRES_TESTS") == "1", "set RUN_POSTGRES_TESTS=1 for disposable PostgreSQL check")
    def test_transaction_retry_update_and_rollback_on_real_schema(self):
        with tempfile.TemporaryDirectory(prefix="example-pg-") as tmp:
            directory = Path(tmp)
            data = directory / "db"
            subprocess.run(["initdb", "-D", str(data), "-A", "trust", "--no-locale"], check=True, capture_output=True)
            subprocess.run(["pg_ctl", "-D", str(data), "-l", str(directory / "postgres.log"), "-o", f"-k {tmp} -c listen_addresses=''", "-w", "start"], check=True, capture_output=True)
            try:
                def sql(text, check=True):
                    return subprocess.run(["psql", "-X", "-h", tmp, "-d", "postgres", "-At", "-v", "ON_ERROR_STOP=1"], input=text, text=True, check=check, capture_output=True)
                schema = (HERE.parents[1] / "backend/supabase/migrations/20260913000002_example_awareness_catalog.sql").read_text()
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


if __name__ == "__main__":
    unittest.main()
