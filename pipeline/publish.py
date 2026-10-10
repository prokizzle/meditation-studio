#!/usr/bin/env python3
"""Prepare, publish as drafts, or promote Example content in the Supabase catalog (SAT-126).

Dry run:   python3 publish.py manifest.json --url https://PROJECT.supabase.co
Drafts:    python3 publish.py manifest.json --url https://PROJECT.supabase.co --live
Promote:   python3 publish.py --promote example-course-id --reviewed-by "Nick, Reviewer" --url ... --live
Unpublish: python3 publish.py --unpublish example-course-id --url ... --live
--live writes drafts only: listed reviewers hear them in the app, listeners do not, until --promote
publishes them. Without --live every mode is a dry run that prints what it would do.
Requires psql and DATABASE_URL for --live, and SUPABASE_SERVICE_ROLE_KEY to upload a manifest's audio.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import parse_qs, quote, unquote, urlparse
from urllib.request import Request, urlopen


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"example-[a-z0-9-]+", value):
        raise ValueError("Content IDs must start with example- and use lowercase letters, digits, hyphens")
    return value


def required_text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected nonempty text")
    return value


def duration(path):
    seconds = float(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", str(path),
    ], text=True))
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"Invalid audio duration: {path}")
    return max(1, round(seconds))


# SAT-124: Studio's chunk tags (SAT-123), checked here as the database checks them
# (backend/supabase/migrations/*_example_chunk_tags.sql) so a bad manifest stops before any upload.
SOURCES = ("recorded", "ai_voice")
DEPTHS = ("standard", "deeper")
WRAP_ROLES = ("check_in", "permission", "deeper", "grounding")
HEALTH_FLAGS = ("claim", "topic")
# A phase or a theme: a lower-case word. The same pattern is checked in the database.
WORD = r"[a-z][a-z_]*"


def choice(value, allowed, name):
    if value not in allowed:
        raise ValueError(f"Invalid {name}: {value!r} (expected one of {', '.join(allowed)})")
    return value


def flag(value, name):
    if not isinstance(value, bool):
        raise ValueError(f"Invalid {name}: expected true or false")
    return value


def tenant_of(manifest):
    tenant = manifest.get("tenant", "example")
    if not isinstance(tenant, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", tenant):
        raise ValueError(f"Invalid tenant: {tenant!r} (an app key, such as example)")
    return tenant


def chunk_tags(section, default_source):
    """The tag columns of one chunk, from its manifest section."""
    phase = section.get("phase")
    if phase is not None and (not isinstance(phase, str) or not re.fullmatch(WORD, phase)):
        raise ValueError(f"Invalid phase: {phase!r} (a lower-case word)")
    themes = section.get("themes", [])
    if not isinstance(themes, list) or not all(isinstance(t, str) and re.fullmatch(WORD, t) for t in themes):
        raise ValueError(f"Invalid themes: {themes!r} (a list of lower-case words)")
    depth = choice(section.get("depth", "standard"), DEPTHS, "depth")
    group, role = section.get("wrapGroup"), section.get("wrapRole")
    if (group is None) != (role is None) or (role is not None and role not in WRAP_ROLES) \
            or (depth == "deeper") != (role == "deeper"):
        raise ValueError(f"Invalid wrap for {section.get('id')}: a deeper chunk names its wrapGroup with "
                         f"wrapRole deeper; its group's chunks take check_in, permission or grounding")
    health = section.get("healthFlag")
    if health is not None:
        choice(health, HEALTH_FLAGS, "health flag")
    return {
        "source": choice(section.get("source", default_source), SOURCES, "source"),
        "phase": phase, "themes": themes, "depth": depth,
        "wrap_group": group, "wrap_role": role,
        "stretchable": flag(section.get("stretchable", False), "stretchable"),
        "course_only": flag(section.get("courseOnly", False), "courseOnly"),
        "health_flag": health,
    }


def check_wrapping(chunks):
    """Rule 1: every deeper chunk has its group's check_in and permission before it and grounding after."""
    for deep in (c for c in chunks if c["depth"] == "deeper"):
        if deep["meditation_id"] is None:
            raise ValueError(f"A template cannot be deeper: {deep['id']}")
        group = [c for c in chunks if c["meditation_id"] == deep["meditation_id"] and c["wrap_group"] == deep["wrap_group"]]
        before = {c["wrap_role"] for c in group if c["order_index"] < deep["order_index"]}
        after = {c["wrap_role"] for c in group if c["order_index"] > deep["order_index"]}
        if not {"check_in", "permission"} <= before or "grounding" not in after:
            raise ValueError(f"Deeper chunk {deep['id']} is not wrapped: needs check_in and permission "
                             f"before it and grounding after it, in group {deep['wrap_group']}")


def prepare(manifest, directory, url, bucket):
    """Validate the whole bundle and measure audio before any remote operation."""
    directory = directory.resolve()
    tenant = tenant_of(manifest)
    default_source = choice(manifest.get("source", "recorded"), SOURCES, "source")
    rows = {"meditations": [], "chunks": [], "courses": []}
    uploads = {}
    seen = set()

    def unique(value):
        value = identifier(value)
        if value in seen:
            raise ValueError(f"Duplicate ID: {value}")
        seen.add(value)
        return value

    def chunks(sections, meditation_id, source):
        if not isinstance(sections, list) or not sections:
            raise ValueError("Each meditation/template bundle needs sections")
        for i, section in enumerate(sections):
            chunk_id = unique(section["id"])
            function = "rescue" if section.get("isRescue") else section["function"]
            if function not in ("intro", "body", "rescue", "closing"):
                raise ValueError(f"Invalid chunk function: {function}")
            path = (directory / section["audio"]).resolve()
            # resolve() collapses '..' and symlinks; require the result to still be
            # inside the manifest's own directory before it is read, hashed, or
            # uploaded (a live publish uploads to the shared catalog's bucket).
            if not path.is_relative_to(directory):
                raise ValueError(f"Audio path escapes manifest directory: {section['audio']}")
            if path.suffix.lower() != ".mp3" or not path.is_file():
                raise ValueError(f"Missing MP3: {path}")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            key = f"example/{digest}.mp3"
            uploads[key] = path
            rows["chunks"].append({
                "id": chunk_id, "meditation_id": meditation_id, "order_index": i,
                "function": function, "text": required_text(section["transcript"]),
                # The bucket is private (SAT-126 PR 2): rows name the object, and the app signs
                # it for a reader the catalog's read policy lets through.
                "audio_url": f"storage://{bucket}/{key}",
                "duration": duration(path),
                "status": "draft", "reviewed_by": None, "tenant": tenant,
                **chunk_tags(section, source),
            })
            if meditation_id is not None and rows["chunks"][-1]["source"] != source:
                raise ValueError(f"Chunk {chunk_id} is {rows['chunks'][-1]['source']} but meditation "
                                 f"{meditation_id} is {source}: a meditation cannot mix recorded and AI-voiced audio")

    for meditation in manifest.get("meditations", []):
        mid = unique(meditation["id"])
        # Every audio item names its source; a meditation's overrides the bundle default.
        source = choice(meditation.get("source", default_source), SOURCES, "source")
        chunks(meditation["sections"], mid, source)
        metadata = meditation["metadata"]
        rows["meditations"].append({
            "id": mid, "title": required_text(metadata["suggestedTitle"]),
            "theme": ", ".join(metadata.get("themes", [])), "has_chunks": True,
            "duration": sum(c["duration"] for c in rows["chunks"] if c["meditation_id"] == mid),
            "author": required_text(meditation.get("author", "Example Teacher")),
            "status": "draft", "reviewed_by": None, "tenant": tenant, "source": source,
        })
    if manifest.get("templates"):
        chunks(manifest["templates"], None, default_source)
    if not rows["chunks"]:
        raise ValueError("Manifest must contain meditations or templates")
    check_wrapping(rows["chunks"])
    if course := manifest.get("course"):
        mids = [m["id"] for m in rows["meditations"]]
        if not mids:
            raise ValueError("A course needs meditations")
        rows["courses"].append({
            "id": unique(course["id"]), "title": required_text(course["title"]),
            "description": course.get("description", ""), "meditation_ids": mids,
            "status": "draft", "reviewed_by": None, "tenant": tenant,
        })
        sources = ({m["source"] for m in rows["meditations"] if m["id"] in mids}
                   | {c["source"] for c in rows["chunks"] if c["meditation_id"] in mids})
        if len(sources) > 1:
            raise ValueError("A course cannot mix recorded and AI-voiced audio")
    return rows, uploads


# This tool only ever writes the Example Awareness Training catalog (see
# backend/supabase/migrations/20260913000002_example_awareness_catalog.sql), not the
# unprefixed BecomingOne catalog tables. Named here once so the record-type keys used
# throughout this module ("meditations", "chunks", "courses") stay readable while the
# SQL always targets the real, prefixed tables.
EXAMPLE_BUCKET = "example-content"

EXAMPLE_TABLES = {
    "meditations": "example_meditations",
    "chunks": "example_chunks",
    "courses": "example_courses",
}


def sql_for(rows, replace_published=False):
    """One transaction, stable IDs, and replacement of this bundle's section lists.

    Every row is written as a draft (SAT-126). Rewriting a row that is already published would take
    it, and the course it is in, back to draft, so that is refused unless replace_published says the
    producer means it; the publish-order checks then fail the commit if another published course
    still holds a meditation that went back to draft.
    """
    statements = ["BEGIN;", "SET LOCAL standard_conforming_strings = on;"]
    if not replace_published:
        ids = [row["id"] for table in ("meditations", "chunks", "courses") for row in rows[table]]
        listed = ", ".join(f"'{identifier(i)}'" for i in ids)
        # Lock the rows before checking them: a --promote committing between the check and the
        # upsert below would otherwise be overwritten as a draft. Tables in status_sql's UPDATE
        # order and rows by id, so a concurrent promote and this run queue rather than deadlock.
        for table in ("chunks", "meditations", "courses"):
            statements.append(
                f"SELECT 1 FROM public.{EXAMPLE_TABLES[table]} WHERE id IN ({listed}) ORDER BY id FOR UPDATE;")
        statements.append(
            "DO $$ BEGIN IF EXISTS ("
            + " UNION ALL ".join(f"SELECT 1 FROM public.{EXAMPLE_TABLES[t]} WHERE status = 'published' AND id IN ({listed})"
                                 for t in ("meditations", "chunks", "courses"))
            + ") THEN RAISE EXCEPTION 'example_live_content' USING DETAIL = "
            "'This manifest rewrites published content. Unpublish it first, or pass --replace-published "
            "to take it back to draft.'; END IF; END $$;")
    # Hex-encoded JSON keeps content out of SQL syntax (including psql metacommands).
    def records(table):
        encoded = json.dumps(rows[table], ensure_ascii=False).encode().hex()
        return f"jsonb_populate_recordset(NULL::public.{EXAMPLE_TABLES[table]}, convert_from(decode('{encoded}', 'hex'), 'UTF8')::jsonb)"

    for table in ("meditations", "chunks", "courses"):
        if not rows[table]:
            continue
        columns = list(rows[table][0])
        names = ", ".join(columns)
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in columns if c != "id")
        statements.append(f"INSERT INTO public.{EXAMPLE_TABLES[table]} ({names}) SELECT {names} FROM {records(table)} ON CONFLICT (id) DO UPDATE SET {updates};")
    if rows["meditations"]:
        statements.append(f"DELETE FROM public.{EXAMPLE_TABLES['chunks']} WHERE meditation_id IN (SELECT id FROM {records('meditations')}) AND id NOT IN (SELECT id FROM {records('chunks')});")
    statements.append("COMMIT;")
    return "\n".join(statements) + "\n"


def status_sql(ids, status, reviewed_by):
    """Promote (status 'published') or unpublish (status 'draft') content, in one transaction.

    A course brings the meditations in it, and a meditation its chunks; a template chunk is named
    on its own. An id that is in no table fails the whole transaction. Promoting records who
    reviewed it and stamps a course's published_at the first time. The publish-order checks run at
    COMMIT, so a meditation another published course still holds cannot be unpublished here.
    """
    if not ids:
        raise ValueError("Name at least one content id")
    listed = ", ".join(f"'{identifier(i)}'" for i in ids)
    if status == "published":
        if not isinstance(reviewed_by, str) or not reviewed_by.strip():
            raise ValueError("Promoting needs --reviewed-by: who reviewed this content")
        reviewer = f"convert_from(decode('{reviewed_by.strip().encode().hex()}', 'hex'), 'UTF8')"
        assignment = f"status = 'published', reviewed_by = {reviewer}"
    elif status == "draft":
        assignment = "status = 'draft', reviewed_by = NULL"
    else:
        raise ValueError(f"Unknown status: {status}")
    return "\n".join([
        "BEGIN;",
        f"CREATE TEMP TABLE _example_ids ON COMMIT DROP AS SELECT unnest(ARRAY[{listed}]::text[]) AS id;",
        "DO $$ DECLARE v_missing text; BEGIN SELECT i.id INTO v_missing FROM pg_temp._example_ids i "
        "WHERE NOT EXISTS (SELECT 1 FROM public.example_courses x WHERE x.id = i.id) "
        "AND NOT EXISTS (SELECT 1 FROM public.example_meditations x WHERE x.id = i.id) "
        "AND NOT EXISTS (SELECT 1 FROM public.example_chunks x WHERE x.id = i.id) LIMIT 1; "
        "IF v_missing IS NOT NULL THEN RAISE EXCEPTION 'example_unknown_id' USING DETAIL = v_missing; END IF; END $$;",
        "INSERT INTO pg_temp._example_ids SELECT unnest(c.meditation_ids) FROM public.example_courses c "
        "WHERE c.id IN (SELECT id FROM pg_temp._example_ids);",
        "INSERT INTO pg_temp._example_ids SELECT c.id FROM public.example_chunks c "
        "WHERE c.meditation_id IN (SELECT id FROM pg_temp._example_ids);",
        f"UPDATE public.example_chunks SET {assignment} WHERE id IN (SELECT id FROM pg_temp._example_ids);",
        f"UPDATE public.example_meditations SET {assignment} WHERE id IN (SELECT id FROM pg_temp._example_ids);",
        f"UPDATE public.example_courses SET {assignment}"
        + (", published_at = coalesce(published_at, now())" if status == "published" else "")
        + " WHERE id IN (SELECT id FROM pg_temp._example_ids);",
        "COMMIT;",
    ]) + "\n"


def request(url, key, method="GET", body=None, content_type="application/json"):
    req = Request(url, data=body, method=method, headers={
        "Authorization": f"Bearer {key}", "apikey": key,
        "Content-Type": content_type, "x-upsert": "true",
    })
    with urlopen(req, timeout=120) as response:
        return response.read()


def redact_url(url_str):
    """Return scheme://host of a URL, redacting userinfo, password, path, query.

    Never falls back to `netloc`: with no hostname (e.g. `postgres://user:password@`),
    `urlparse` still leaves `netloc` populated with the userinfo, and emitting it would
    leak the credential this function exists to hide.
    """
    if not url_str:
        return "<empty>"
    try:
        parsed = urlparse(url_str)
        if not parsed.scheme or not parsed.netloc:
            return "<invalid>"
        if not parsed.hostname:
            return f"{parsed.scheme}://<invalid host>"
        return f"{parsed.scheme}://{parsed.hostname}"
    except Exception:
        return "<parse-error>"


def pg_env(database_url):
    """Parse a postgres:// URI into libpq PG* environment variables.

    psql reads PGDATABASE as a bare database name, not a connection URI, so passing
    the full DATABASE_URL through PGDATABASE silently breaks every live publish. Parse
    it once here into the discrete PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE (and
    PGSSLMODE, if present) variables libpq actually reads, keeping the password out of
    argv/ps by passing it through the child environment rather than a CLI flag.
    """
    parsed = urlparse(database_url)
    if parsed.scheme not in ("postgres", "postgresql"):
        raise ValueError(f"DATABASE_URL must be a postgres:// URI, got: {redact_url(database_url)}")
    if not parsed.hostname:
        raise ValueError(f"DATABASE_URL is missing a host: {redact_url(database_url)}")
    env = {"PGHOST": parsed.hostname}
    if parsed.port:
        env["PGPORT"] = str(parsed.port)
    if parsed.username:
        env["PGUSER"] = unquote(parsed.username)
    if parsed.password:
        env["PGPASSWORD"] = unquote(parsed.password)
    database = unquote(parsed.path.lstrip("/"))
    if not database:
        raise ValueError(f"DATABASE_URL is missing a database name: {redact_url(database_url)}")
    env["PGDATABASE"] = database
    sslmode = parse_qs(parsed.query).get("sslmode")
    if sslmode:
        env["PGSSLMODE"] = sslmode[0]
    return env


def psql_env(database):
    """The child environment psql runs in: discrete PG* variables, never the URI or the key."""
    # Never pass raw DATABASE_URL in env to subprocess; extract only what psql needs.
    try:
        pg = pg_env(database)
    except ValueError as e:
        raise ValueError(f"Failed to parse DATABASE_URL: {redact_url(database)}") from e
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG") and k not in ("DATABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")}
    env.update(pg)
    # Fail before anything else if psql/DB credentials are unavailable. No secret CLI args.
    try:
        subprocess.run(["psql", "-X", "-v", "ON_ERROR_STOP=1", "-c", "SELECT 1"], env=env, check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        raise ValueError(f"Database connection failed at {redact_url(database)}") from e
    return env


def run_sql(sql, env, database):
    try:
        subprocess.run(["psql", "-X", "-v", "ON_ERROR_STOP=1"], input=sql, text=True, env=env, check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or "").strip().splitlines()
        reason = next((line for line in detail if "example_" in line), "")
        raise ValueError(f"SQL publish failed at {redact_url(database)}" + (f": {reason}" if reason else "")) from e


def change_status(ids, status, reviewed_by):
    database = os.environ.get("DATABASE_URL")
    if not database:
        raise ValueError("--live requires DATABASE_URL")
    run_sql(status_sql(ids, status, reviewed_by), psql_env(database), database)


def publish(rows, uploads, url, bucket, replace_published=False):
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    database = os.environ.get("DATABASE_URL")
    if not key or not database:
        raise ValueError("--live requires SUPABASE_SERVICE_ROLE_KEY and DATABASE_URL")
    env = psql_env(database)
    buckets = json.loads(request(f"{url}/storage/v1/bucket", key))
    info = next((item for item in buckets if item["id"] == bucket), None)
    # The bucket and its read policy come from the migration *_example_private_audio.sql. Creating
    # one here would skip that policy; a public one would serve drafts to anyone with a URL.
    if info is None:
        raise ValueError(f"Bucket {bucket} does not exist: apply the Example private-audio migration first")
    if info.get("public") is not False:
        raise ValueError(f"Bucket {bucket} is public; Example audio must be in a private bucket")
    for name, path in uploads.items():
        request(f"{url}/storage/v1/object/{quote(bucket)}/{name}", key, "POST", path.read_bytes(), "audio/mpeg")
    # Hash-addressed audio never overwrites a previous edition. Failed SQL may leave
    # unreferenced audio; retry the same manifest to finish, without deleting assets.
    run_sql(sql_for(rows, replace_published), env, database)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", type=Path, nargs="?")
    parser.add_argument("--url", default=os.environ.get("SUPABASE_URL"), required=False)
    # Fixed: the read policy in *_example_private_audio.sql covers this bucket only.
    parser.add_argument("--bucket", default=EXAMPLE_BUCKET, choices=[EXAMPLE_BUCKET])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--promote", nargs="+", metavar="ID", help="publish these ids (a course brings its meditations and their chunks)")
    parser.add_argument("--unpublish", nargs="+", metavar="ID", help="take these ids back to draft")
    parser.add_argument("--reviewed-by", help="who reviewed the content being promoted")
    parser.add_argument("--replace-published", action="store_true", help="let a manifest take published content back to draft")
    args = parser.parse_args()
    modes = [bool(args.manifest), bool(args.promote), bool(args.unpublish)]
    if sum(modes) != 1:
        parser.error("Give exactly one of: a manifest, --promote IDS, or --unpublish IDS")
    if args.promote and not (args.reviewed_by or "").strip():
        parser.error("--promote needs --reviewed-by: who reviewed this content")
    url = (args.url or "").rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.path or parsed.username or parsed.password or parsed.query or parsed.fragment:
        parser.error("Set SUPABASE_URL or --url to the target project's origin")
    if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        parser.error("Remote Supabase URLs must use HTTPS")
    if args.promote or args.unpublish:
        ids, status = (args.promote, "published") if args.promote else (args.unpublish, "draft")
        sql = status_sql(ids, status, args.reviewed_by)
        print(json.dumps({"target": url, "live": args.live, "status": status, "ids": ids,
                          "reviewed_by": args.reviewed_by}, indent=2))
        if args.live:
            change_status(ids, status, args.reviewed_by)
            print("Published: listeners can now hear it." if status == "published"
                  else "Back to draft: only listed reviewers can hear it.")
        else:
            print(sql)
            print("Dry run only. --live applies it.")
        return
    manifest = json.loads(args.manifest.read_text())
    rows, uploads = prepare(manifest, args.manifest.resolve().parent, url, args.bucket)
    print(json.dumps({"target": url, "bucket": args.bucket, "live": args.live, "rows": rows}, indent=2))
    if args.live:
        publish(rows, uploads, url, args.bucket, args.replace_published)
        print("Written as drafts: listed reviewers can hear them in the app; listeners cannot until "
              "--promote publishes them.")
    else:
        print("Dry run only. --live writes the manifest as drafts; --promote publishes after review.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(f"Publish failed: {error}", file=sys.stderr)
        sys.exit(1)
