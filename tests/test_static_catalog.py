"""Offline checks for static_catalog.py: the Example catalog as files on Firebase Hosting (goodparts-dfkb)."""
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from meditation_studio import publish
from meditation_studio import static_catalog as sc


def png(width=1024, height=1024, shade=0x80):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes([shade]) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def section(sid, audio, **extra):
    return {"id": sid, "function": extra.pop("function", "body"), "audio": audio,
            "transcript": "Notice the breath.", **extra}


def bundle(course="example-course-a", day="example-day-1", talk=True):
    sections = [section(f"{day}-intro", "intro.mp3", function="intro"),
                section(f"{day}-close", "close.mp3", function="closing", groundingEnd=True)]
    manifest = {
        "course": {"id": course, "title": "Course A", "description": "Two days.", "cover": "course.png"},
        "author": "Test Teacher",
        "meditations": [{"id": day, "metadata": {"suggestedTitle": "Day 1", "themes": ["awareness"]},
                         "sections": sections}],
        "sessions": [{"id": f"{course}-s1", "order": 1, "title": "Session 1", "meditationId": day,
                      "notice": "Sit somewhere quiet.", "cover": "session.png"}],
    }
    if talk:
        manifest["sessions"][0]["talk"] = {"id": f"{day}-talk", "title": "Talk 1", "audio": "talk.mp3"}
    return manifest


def write_bundle(directory, manifest, audio=("intro.mp3", "close.mp3", "talk.mp3")):
    for name in audio:
        (directory / name).write_bytes(f"mp3:{name}".encode())
    (directory / "course.png").write_bytes(png(shade=0x10))
    (directory / "session.png").write_bytes(png(shade=0x20))
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest))
    return path


def listed(site):
    return sorted(str(p.relative_to(site)) for p in site.rglob("*") if p.is_file())


class StaticCatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.site = root / "site"
        self.bundle_dir = root / "bundle"
        self.bundle_dir.mkdir()
        self.duration = patch.object(publish, "duration", return_value=30)
        self.duration.start()

    def tearDown(self):
        self.duration.stop()
        self.tmp.cleanup()

    def publish(self, manifest, **kwargs):
        path = write_bundle(self.bundle_dir, manifest)
        return sc.publish_manifest(self.site, path, reviewed_by="Nick", write=True, **kwargs)

    def test_publish_writes_published_rows_with_relative_hash_paths_and_copies_assets(self):
        doc = self.publish(bundle())
        on_disk = json.loads((self.site / "catalog.json").read_text())
        self.assertEqual(doc, on_disk)
        self.assertEqual(doc["schema"], 1)
        self.assertEqual([m["id"] for m in doc["meditations"]], ["example-day-1"])
        intro = next(c for c in doc["chunks"] if c["id"] == "example-day-1-intro")
        self.assertEqual(intro["audio_url"], f"audio/{sha(b'mp3:intro.mp3')}.mp3")
        self.assertEqual(sorted(intro), ["audio_url", "duration", "function", "id", "meditation_id", "order_index"])
        self.assertEqual(doc["courses"][0]["cover_asset"], f"covers/{sha(png(shade=0x10))}.png")
        self.assertEqual(doc["course_sessions"][0]["talk_id"], "example-day-1-talk")
        self.assertEqual(doc["talks"][0]["duration"], 30)
        for table in ("meditations", "courses", "talks", "course_sessions"):
            for row in doc[table]:
                self.assertFalse({"status", "reviewed_by", "tenant", "source", "text"} & set(row), row)
        self.assertEqual(listed(self.site), sorted([
            "catalog.json", "retained.json",
            f"audio/{sha(b'mp3:intro.mp3')}.mp3", f"audio/{sha(b'mp3:close.mp3')}.mp3",
            f"audio/{sha(b'mp3:talk.mp3')}.mp3",
            f"covers/{sha(png(shade=0x10))}.png", f"covers/{sha(png(shade=0x20))}.png",
        ]))
        self.assertTrue(doc["courses"][0]["published_at"])

    def test_dry_run_writes_nothing(self):
        path = write_bundle(self.bundle_dir, bundle())
        doc = sc.publish_manifest(self.site, path, reviewed_by="Nick", write=False)
        self.assertEqual(len(doc["chunks"]), 2)
        self.assertFalse(self.site.exists())

    def test_republish_replaces_sections_keeps_cover_and_removes_orphan_files(self):
        first = self.publish(bundle())
        published_at = first["courses"][0]["published_at"]
        manifest = bundle(talk=False)
        manifest["meditations"][0]["sections"] = [section("example-day-1-close", "close.mp3", function="closing", groundingEnd=True)]
        del manifest["course"]["cover"]
        path = write_bundle(self.bundle_dir, manifest)
        (self.bundle_dir / "close.mp3").write_bytes(b"mp3:close-v2")
        doc = sc.publish_manifest(self.site, path, reviewed_by="Nick", write=True)
        self.assertEqual([c["id"] for c in doc["chunks"]], ["example-day-1-close"])
        self.assertEqual(doc["talks"], [])
        self.assertIsNone(doc["course_sessions"][0]["talk_id"])
        self.assertEqual(doc["courses"][0]["cover_asset"], f"covers/{sha(png(shade=0x10))}.png")
        self.assertEqual(doc["courses"][0]["published_at"], published_at)
        kept = sorted([
            "catalog.json", "retained.json", f"audio/{sha(b'mp3:close-v2')}.mp3",
            f"covers/{sha(png(shade=0x10))}.png", f"covers/{sha(png(shade=0x20))}.png",
        ])
        # A phone that read the previous catalog this run still plays: its files go on the next write.
        superseded = [f"audio/{sha(b'mp3:intro.mp3')}.mp3", f"audio/{sha(b'mp3:close.mp3')}.mp3",
                      f"audio/{sha(b'mp3:talk.mp3')}.mp3"]
        self.assertEqual(listed(self.site), sorted(kept + superseded))
        # The grace list is committed with the catalog, so a clean checkout's sync restores those files.
        self.assertEqual(json.loads((self.site / "retained.json").read_text()), sorted(superseded))
        sc.publish_manifest(self.site, path, reviewed_by="Nick", write=True)
        self.assertEqual(listed(self.site), kept)
        self.assertEqual(json.loads((self.site / "retained.json").read_text()), [])

    def test_unpublish_course_removes_its_closure_but_keeps_shared_rows(self):
        self.publish(bundle())
        other = bundle(course="example-course-b", day="example-day-2", talk=False)
        other["meditations"][0]["sections"] = [section("example-day-2-close", "intro.mp3", function="closing", groundingEnd=True)]
        self.publish(other)
        doc = sc.unpublish(self.site, ["example-course-a"], write=True)
        self.assertEqual([c["id"] for c in doc["courses"]], ["example-course-b"])
        self.assertEqual([m["id"] for m in doc["meditations"]], ["example-day-2"])
        self.assertEqual(doc["talks"], [])
        self.assertEqual([s["id"] for s in doc["course_sessions"]], ["example-course-b-s1"])
        # Day 2 reuses intro.mp3's bytes, so that file stays; day 1's other audio goes on the next write.
        self.assertIn(f"audio/{sha(b'mp3:talk.mp3')}.mp3", listed(self.site))
        self.publish(other)
        self.assertIn(f"audio/{sha(b'mp3:intro.mp3')}.mp3", listed(self.site))
        self.assertNotIn(f"audio/{sha(b'mp3:talk.mp3')}.mp3", listed(self.site))
        with self.assertRaisesRegex(ValueError, "example-nope"):
            sc.unpublish(self.site, ["example-nope"], write=False)
        with self.assertRaisesRegex(ValueError, "session"):
            sc.unpublish(self.site, ["example-course-b-s1"], write=False)

    def test_unpublish_refuses_a_meditation_or_talk_a_surviving_course_holds(self):
        self.publish(bundle())
        with self.assertRaisesRegex(ValueError, "example-day-1 .*example-course-a"):
            sc.unpublish(self.site, ["example-day-1"], write=False)
        with self.assertRaisesRegex(ValueError, "example-day-1-talk .*example-course-a"):
            sc.unpublish(self.site, ["example-day-1-talk"], write=False)
        # Named together with the course that holds them, they go with it.
        doc = sc.unpublish(self.site, ["example-course-a", "example-day-1", "example-day-1-talk"], write=False)
        self.assertEqual(doc["meditations"], [])
        self.assertEqual(doc["talks"], [])
        # A chunk is never unpublished on its own: the meditation would be left without its audio.
        with self.assertRaisesRegex(ValueError, "example-day-1-intro is a chunk"):
            sc.unpublish(self.site, ["example-day-1-intro"], write=False)

    def test_unpublish_refuses_an_id_two_tables_share(self):
        self.publish(bundle())
        other = bundle(course="example-day-1", day="example-day-9", talk=False)  # a course named like day 1's meditation
        other["meditations"][0]["sections"] = [section("example-day-9-close", "close.mp3", function="closing", groundingEnd=True)]
        self.publish(other)
        with self.assertRaisesRegex(ValueError, "example-day-1 is in both meditations and courses"):
            sc.unpublish(self.site, ["example-day-1"], write=False)

    def test_write_catalog_checks_for_missing_files_before_it_changes_anything(self):
        doc = self.publish(bundle())
        before = {str(p.relative_to(self.site)): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}
        gone = next(k for k in before if k.startswith("audio/"))
        (self.site / gone).unlink()
        changed = json.loads(json.dumps(doc))
        changed["courses"][0]["title"] = "Renamed"
        with self.assertRaisesRegex(ValueError, gone):
            sc.write_catalog(self.site, changed, {})
        self.assertEqual(json.loads((self.site / "catalog.json").read_text()), doc)
        self.assertEqual(len(listed(self.site)), len(before) - 1)
        # A file arriving in this same write counts as present.
        sc.write_catalog(self.site, changed, {gone: before[gone]})
        self.assertEqual(json.loads((self.site / "catalog.json").read_text())["courses"][0]["title"], "Renamed")

    def test_supabase_rows_pages_past_postgrests_row_cap(self):
        pages = [[{"id": f"example-{i}"} for i in range(start, min(start + 1000, 2300))] for start in (0, 1000, 2000)]
        ranges = []

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(self.body).encode()

        def fake_urlopen(request, timeout):
            ranges.append(request.get_header("Range"))
            return Response(pages[len(ranges) - 1])

        with patch.object(sc, "urlopen", side_effect=fake_urlopen):
            rows = sc.supabase_rows("https://p.supabase.co", "k", "example_chunks")
        self.assertEqual(len(rows), 2300)
        self.assertEqual(ranges, ["0-999", "1000-1999", "2000-2999"])

    def test_validate_catalog_names_dangling_references_and_bad_paths(self):
        doc = self.publish(bundle())
        self.assertEqual(sc.validate_catalog(doc), [])
        broken = json.loads(json.dumps(doc))
        broken["course_sessions"][0]["meditation_id"] = "example-missing"
        broken["chunks"][0]["audio_url"] = "https://elsewhere.example/a.mp3"
        problems = sc.validate_catalog(broken)
        self.assertTrue(any("example-missing" in p for p in problems), problems)
        self.assertTrue(any("audio_url" in p for p in problems), problems)
        self.assertEqual(sc.validate_catalog({**doc, "schema": 2}), ["schema must be 1"])

    def test_import_supabase_takes_published_rows_and_verified_objects(self):
        intro, close = b"mp3:intro", b"mp3:close"
        cover = png()
        rows = {
            "example_meditations": [
                {"id": "example-day-1", "title": "Day 1", "theme": "awareness", "has_chunks": True, "duration": 600,
                 "audio_url": None, "cover_asset": None, "mantra": None, "author": "Test Teacher",
                 "ambient_url": None, "ambient_label": None, "status": "published"}],
            "example_chunks": [
                {"id": "example-day-1-intro", "meditation_id": "example-day-1", "order_index": 0, "function": "intro",
                 "text": "secret transcript", "audio_url": f"storage://example-content/example/{sha(intro)}.mp3",
                 "duration": 30, "status": "published"},
                {"id": "example-day-1-close", "meditation_id": "example-day-1", "order_index": 1, "function": "closing",
                 "text": "t", "audio_url": f"storage://example-content/example/{sha(close)}.mp3", "duration": 30,
                 "status": "published"}],
            "example_courses": [
                {"id": "example-course-a", "title": "Course A", "meditation_ids": ["example-day-1"], "description": "",
                 "cover_asset": f"storage://example-content/example/{sha(cover)}.png", "sort_order": None,
                 "published_at": "2026-10-01T00:00:00+00:00", "status": "published"}],
            "example_talks": [],
            "example_course_sessions": [
                {"id": "example-course-a-s1", "course_id": "example-course-a", "order_index": 1, "title": "S1",
                 "description": "", "talk_id": None, "meditation_id": "example-day-1", "notice": "n",
                 "cover_asset": None, "status": "published"}],
        }
        objects = {f"example/{sha(intro)}.mp3": intro, f"example/{sha(close)}.mp3": close, f"example/{sha(cover)}.png": cover}
        calls = []

        def fake_rows(url, key, table):
            calls.append((url, table))
            return rows[table]

        with patch.object(sc, "supabase_rows", side_effect=fake_rows), \
                patch.object(sc, "supabase_object", side_effect=lambda url, key, k: objects[k]):
            doc = sc.import_supabase(self.site, "https://p.supabase.co", "service-key", write=True)
        self.assertEqual({t for _, t in calls}, set(rows))
        self.assertEqual(doc["chunks"][0]["audio_url"], f"audio/{sha(intro)}.mp3")
        self.assertNotIn("text", doc["chunks"][0])
        self.assertEqual(doc["courses"][0]["cover_asset"], f"covers/{sha(cover)}.png")
        self.assertEqual(sc.validate_catalog(doc), [])
        self.assertEqual((self.site / f"audio/{sha(intro)}.mp3").read_bytes(), intro)
        objects[f"example/{sha(close)}.mp3"] = b"tampered"
        with patch.object(sc, "supabase_rows", side_effect=fake_rows), \
                patch.object(sc, "supabase_object", side_effect=lambda url, key, k: objects[k]), \
                self.assertRaisesRegex(ValueError, "sha256"):
            sc.import_supabase(self.site, "https://p.supabase.co", "service-key", write=True)

    def test_check_verifies_live_catalog_and_every_asset(self):
        doc = self.publish(bundle())
        files = {str(p.relative_to(self.site)): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}

        def fetch(url):
            path = url.removeprefix("https://host.example/")
            if path not in files:
                raise sc.FetchError(url, 404)
            return files[path]

        with patch.object(sc, "fetch_bytes", side_effect=fetch):
            self.assertEqual(sc.check_site("https://host.example", supabase=None), [])
            missing = json.loads(files["catalog.json"])
            missing["chunks"][0]["audio_url"] = "audio/" + "0" * 64 + ".mp3"
            files["catalog.json"] = json.dumps(missing).encode()
            problems = sc.check_site("https://host.example", supabase=None)
        self.assertTrue(any("404" in p for p in problems), problems)
        files = {str(p.relative_to(self.site)): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}
        bad = next(k for k in files if k.startswith("audio/"))
        files[bad] = b"not the bytes"
        with patch.object(sc, "fetch_bytes", side_effect=fetch):
            problems = sc.check_site("https://host.example", supabase=None)
        self.assertTrue(any("sha256" in p for p in problems), problems)

    def test_check_compares_published_supabase_rows_against_the_site(self):
        doc = self.publish(bundle())
        files = {str(p.relative_to(self.site)): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}
        audio = f"storage://example-content/example/{sha(b'mp3:intro.mp3')}.mp3"
        rows = {
            "example_meditations": [{"id": "example-day-1", "status": "published", "audio_url": None, "cover_asset": None}],
            "example_chunks": [{"id": "example-day-1-intro", "status": "published", "audio_url": audio},
                              {"id": "example-day-1-extra", "status": "published",
                               "audio_url": "storage://example-content/example/" + "1" * 64 + ".mp3"},
                              {"id": "example-day-1-close", "status": "draft", "audio_url": audio}],
            "example_courses": [{"id": "example-course-a", "status": "published", "cover_asset": None}],
            "example_talks": [{"id": "example-day-1-talk", "status": "published",
                              "audio_url": f"storage://example-content/example/{sha(b'mp3:talk.mp3')}.mp3", "cover_asset": None}],
            "example_course_sessions": [{"id": "example-course-a-s1", "status": "published", "cover_asset": None}],
        }
        with patch.object(sc, "fetch_bytes", side_effect=lambda u: files[u.removeprefix("https://host.example/")]), \
                patch.object(sc, "supabase_rows", side_effect=lambda url, key, t: rows[t]):
            problems = sc.check_site("https://host.example", supabase=("https://p.supabase.co", "k"))
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(any("example-day-1-extra" in p for p in problems), problems)
        self.assertTrue(any("example-day-1-close" in p and "draft" in p for p in problems), problems)

    def test_sync_downloads_only_missing_referenced_assets(self):
        self.publish(bundle())
        files = {str(p.relative_to(self.site)): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}
        gone = next(k for k in files if k.startswith("audio/"))
        (self.site / gone).unlink()
        fetched = []

        def fetch(url):
            fetched.append(url)
            return files[url.removeprefix("https://host.example/")]

        with patch.object(sc, "fetch_bytes", side_effect=fetch):
            downloaded = sc.sync_assets(self.site, "https://host.example")
        self.assertEqual(downloaded, [gone])
        self.assertEqual(fetched, [f"https://host.example/{gone}"])
        self.assertEqual((self.site / gone).read_bytes(), files[gone])

    def test_sync_restores_retained_files_and_forgets_one_the_site_no_longer_has(self):
        self.publish(bundle())
        live = {str(p.relative_to(self.site)): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}
        manifest = bundle(talk=False)
        manifest["meditations"][0]["sections"] = [section("example-day-1-close", "close.mp3", function="closing", groundingEnd=True)]
        self.publish(manifest)
        retained = json.loads((self.site / "retained.json").read_text())
        self.assertEqual(len(retained), 2)
        for relative in retained:  # a clean checkout: the gitignored grace files are not there
            (self.site / relative).unlink()
        never_live = retained[0]
        del live[never_live]

        def fetch(url):
            path = url.removeprefix("https://host.example/")
            if path not in live:
                raise sc.FetchError(url, 404)
            return live[path]

        with patch.object(sc, "fetch_bytes", side_effect=fetch):
            downloaded = sc.sync_assets(self.site, "https://host.example")
        self.assertEqual(downloaded, [retained[1]])
        self.assertTrue((self.site / retained[1]).exists())
        self.assertEqual(json.loads((self.site / "retained.json").read_text()), [retained[1]])

    def test_main_requires_reviewed_by_and_write_flag(self):
        path = write_bundle(self.bundle_dir, bundle())
        with self.assertRaises(SystemExit), patch("sys.stderr"):
            sc.main(["--site-dir", str(self.site), "publish", str(path)])
        with patch("sys.stdout"):
            sc.main(["--site-dir", str(self.site), "publish", str(path), "--reviewed-by", "Nick"])
        self.assertFalse(self.site.exists())
        with patch("sys.stdout"):
            sc.main(["--site-dir", str(self.site), "publish", str(path), "--reviewed-by", "Nick", "--write"])
        self.assertTrue((self.site / "catalog.json").exists())


if __name__ == "__main__":
    unittest.main()


FIREBASE_JSON = sc.EXAMPLE_DIR / "firebase" / "firebase.json"


class FirebaseHostingConfigTest(unittest.TestCase):
    # The Hosting config is in the example-awareness repository; without that checkout there is nothing to compare.
    @unittest.skipUnless(FIREBASE_JSON.is_file(), "example-awareness checkout not found (set EXAMPLE_AWARENESS_DIR)")
    def test_firebase_json_serves_the_site_directory_static_catalog_writes(self):
        import json as _json

        firebase_json = FIREBASE_JSON
        hosting = _json.loads(firebase_json.read_text())["hosting"]
        site = next(h for h in hosting if h["site"] == "example-content")
        self.assertEqual((firebase_json.parent / site["public"]).resolve(), sc.DEFAULT_SITE_DIR.resolve())
        self.assertEqual(sc.DEFAULT_BASE_URL, "https://example-content.web.app")
        sources = {h["source"] for h in site["headers"]}
        self.assertEqual(sources, {"/audio/**", "/covers/**", "/catalog.json"})
        ignore = site.get("ignore", [])
        self.assertIn("**/*.md", ignore)
