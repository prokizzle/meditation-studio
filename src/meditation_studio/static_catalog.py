#!/usr/bin/env python3
"""The Example Awareness Training catalog as files on Firebase Hosting (goodparts-dfkb).

The site directory (default firebase/hosting/example-content in the private example-awareness
checkout that EXAMPLE_AWARENESS_DIR names, else a sibling example-awareness checkout; or --site-dir)
holds catalog.json and the
content-hash-named audio and cover files it refers to. The app reads catalog.json and resolves
each relative path against the catalog's URL. Everything in the directory is public and
published: there is no draft stage here. Review a manifest's audio before publishing it.

  python3 static_catalog.py publish output/<name>/manifest.json --reviewed-by "<who reviewed>" [--write]
  python3 static_catalog.py unpublish example-course-id [--write]
  python3 static_catalog.py import-supabase [--write]     SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY
  python3 static_catalog.py sync                          fetch every asset the live catalog names
  python3 static_catalog.py check [--supabase]            verify the live site (and compare to the DB)

Without --write, publish, unpublish and import-supabase print what they would write. catalog.json
is committed; the audio and covers are not (re-fetch them with `sync` before a deploy, so a deploy
never drops a file the catalog names). A file the catalog no longer names survives one more write,
so a phone that read the previous catalog this run still plays, and is deleted on the write after
that. Those files are listed in retained.json, committed beside catalog.json, so `sync` on a clean
checkout restores them too. To make unpublished audio unreachable at once, make a second write
(any publish or unpublish) before the deploy.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from meditation_studio import publish

HERE = Path(__file__).resolve().parent
# The catalog schema migrations live in the goodparts-backend repository: GOODPARTS_BACKEND_DIR names
# that checkout, else a goodparts-backend checkout beside this repository is assumed.
BACKEND_DIR = Path(os.environ.get("GOODPARTS_BACKEND_DIR") or HERE.parent.parent.parent.parent / "goodparts-backend")
# The catalog and its Hosting config (firebase/firebase.json) live in the private example-awareness repository: EXAMPLE_AWARENESS_DIR names that
# checkout, else a example-awareness checkout beside this repository is assumed.
EXAMPLE_DIR = Path(os.environ.get("EXAMPLE_AWARENESS_DIR") or HERE.parent.parent.parent.parent / "example-awareness")
DEFAULT_SITE_DIR = EXAMPLE_DIR / "firebase" / "hosting" / "example-content"
DEFAULT_BASE_URL = "https://example-content.web.app"
SCHEMA = 1
CATALOG = "example"
CATALOG_FILE = "catalog.json"
RETAINED_FILE = "retained.json"  # the files kept one write past the catalog naming them (sorted list)
TABLES = ("meditations", "chunks", "courses", "talks", "course_sessions")
SUPABASE_TABLES = {
    "meditations": "example_meditations", "chunks": "example_chunks", "courses": "example_courses",
    "talks": "example_talks", "course_sessions": "example_course_sessions",
}
# The columns the app reads (apps/becomingone/src/supabase/catalog.ts), minus status, which is
# implied, and minus a chunk's text, which the app never reads and which stays out of a public file.
COLUMNS = {
    "meditations": ("id", "title", "theme", "has_chunks", "duration", "audio_url", "cover_asset", "mantra",
                    "author", "ambient_url", "ambient_label"),
    "chunks": ("id", "meditation_id", "order_index", "function", "audio_url", "duration"),
    "courses": ("id", "title", "meditation_ids", "description", "cover_asset", "sort_order", "published_at"),
    "talks": ("id", "title", "author", "duration", "audio_url", "cover_asset"),
    "course_sessions": ("id", "course_id", "order_index", "title", "description", "talk_id", "meditation_id",
                        "notice", "cover_asset"),
}
ASSET_COLUMNS = ("audio_url", "cover_asset")
SORT_KEYS = {
    "chunks": lambda r: (r["meditation_id"] or "", r["order_index"], r["id"]),
    "course_sessions": lambda r: (r["course_id"], r["order_index"], r["id"]),
}
AUDIO_PATH = re.compile(r"^audio/[0-9a-f]{64}\.mp3$")
COVER_PATH = re.compile(r"^covers/[0-9a-f]{64}\.png$")
STORAGE_OBJECT = re.compile(r"^storage://example-content/(example/([0-9a-f]{64})\.(mp3|png))$")


class FetchError(Exception):
    def __init__(self, url, status):
        super().__init__(f"{url}: HTTP {status}")
        self.url, self.status = url, status


# --- the catalog document ---------------------------------------------------------------------

def empty_catalog():
    return {"schema": SCHEMA, "catalog": CATALOG, "generated_at": None, **{t: [] for t in TABLES}}


def read_catalog(site):
    path = Path(site) / CATALOG_FILE
    if not path.exists():
        return empty_catalog()
    doc = json.loads(path.read_text())
    problems = validate_catalog(doc)
    if problems:
        raise ValueError(f"{path} is not a valid catalog: " + "; ".join(problems))
    return doc


def normalized(doc):
    """Rows sorted and projected to the app's columns, with a fresh generated_at."""
    out = {"schema": SCHEMA, "catalog": CATALOG, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    for table in TABLES:
        rows = [{c: row.get(c) for c in COLUMNS[table]} for row in doc[table]]
        out[table] = sorted(rows, key=SORT_KEYS.get(table, lambda r: r["id"]))
    return out


def asset_paths(doc):
    """Every relative asset path a catalog names."""
    return {row[c] for table in TABLES for row in doc[table] for c in ASSET_COLUMNS if row.get(c)}


def validate_catalog(doc):
    """Problems with a catalog document: shape, path forms, and references between its rows."""
    problems = []
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return [f"schema must be {SCHEMA}"]
    if doc.get("catalog") != CATALOG:
        problems.append(f"catalog must be {CATALOG!r}")
    for table in TABLES:
        if not isinstance(doc.get(table), list):
            problems.append(f"{table} must be a list")
    if problems:
        return problems
    ids = {table: {row.get("id") for row in doc[table]} for table in TABLES}
    for table in TABLES:
        for row in doc[table]:
            problems.extend(_row_problems(table, row, ids))
    for table in TABLES:
        if len(ids[table]) != len(doc[table]):
            problems.append(f"{table}: duplicate ids")
    return problems


def _row_problems(table, row, ids):
    problems = []
    rid = row.get("id")
    if not isinstance(rid, str) or not re.fullmatch(r"example-[a-z0-9-]+", rid):
        return [f"{table}: invalid id {rid!r}"]
    for column in COLUMNS[table]:
        if column not in row:
            problems.append(f"{table} {rid}: missing {column}")
    audio = row.get("audio_url")
    if audio is not None and not AUDIO_PATH.match(audio):
        problems.append(f"{table} {rid}: audio_url must be audio/<sha256>.mp3")
    cover = row.get("cover_asset")
    if cover is not None and not COVER_PATH.match(cover):
        problems.append(f"{table} {rid}: cover_asset must be covers/<sha256>.png")
    if table in ("chunks", "talks") and audio is None:
        problems.append(f"{table} {rid}: needs audio_url")
    refs = {"chunks": [("meditation_id", "meditations")],
            "course_sessions": [("course_id", "courses"), ("meditation_id", "meditations"), ("talk_id", "talks")]}
    for column, target in refs.get(table, []):
        value = row.get(column)
        if value is not None and value not in ids[target]:
            problems.append(f"{table} {rid}: {column} {value} is in no {target} row")
    if table == "courses":
        for mid in row.get("meditation_ids") or []:
            if mid not in ids["meditations"]:
                problems.append(f"courses {rid}: meditation_ids names {mid}, which is in no meditations row")
    if table == "meditations" and not row.get("has_chunks") and audio is None:
        problems.append(f"meditations {rid}: a whole-audio meditation needs audio_url")
    return problems


def write_catalog(site, doc, assets):
    """Write catalog.json and the assets it names. A file neither this catalog nor the one it
    replaces names is deleted (the one-write grace the module doc describes). Refuses, before it
    changes anything, a catalog that names a file neither on disk nor in `assets`."""
    site = Path(site)
    problems = validate_catalog(doc)
    if problems:
        raise ValueError("Refusing to write an invalid catalog: " + "; ".join(problems))
    wanted = asset_paths(doc)
    missing = sorted(p for p in wanted if p not in assets and not (site / p).exists())
    if missing:
        raise ValueError("Catalog names files not in the site directory; run sync first: " + ", ".join(missing))
    retained = sorted(_named_by_current_catalog(site) - wanted)
    for folder in ("audio", "covers"):
        (site / folder).mkdir(parents=True, exist_ok=True)
    for relative, data in assets.items():
        (site / relative).write_bytes(data)
    for folder in ("audio", "covers"):
        for path in (site / folder).iterdir():
            if f"{folder}/{path.name}" not in wanted and f"{folder}/{path.name}" not in retained:
                path.unlink()
    (site / CATALOG_FILE).write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    write_retained(site, retained)


def read_retained(site):
    """The grace files retained.json lists, or none."""
    path = Path(site) / RETAINED_FILE
    if not path.exists():
        return []
    listed = json.loads(path.read_text())
    if not isinstance(listed, list) or not all(AUDIO_PATH.match(p) or COVER_PATH.match(p) for p in listed):
        raise ValueError(f"{path} must be a list of audio/<sha256>.mp3 and covers/<sha256>.png paths")
    return sorted(listed)


def write_retained(site, retained):
    (Path(site) / RETAINED_FILE).write_text(json.dumps(sorted(retained), indent=2) + "\n")


def _named_by_current_catalog(site):
    """The asset paths the catalog.json being replaced names, or none when there is no usable one."""
    path = Path(site) / CATALOG_FILE
    if not path.exists():
        return set()
    try:
        doc = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    if validate_catalog(doc):
        return set()
    return asset_paths(doc)


def hashed_path(data, kind):
    folder, suffix = ("audio", "mp3") if kind == "mp3" else ("covers", "png")
    return f"{folder}/{hashlib.sha256(data).hexdigest()}.{suffix}"


# --- publish and unpublish ---------------------------------------------------------------------

def publish_manifest(site, manifest_path, reviewed_by, write):
    """Validate a manifest with publish.prepare and merge it, published, into the catalog."""
    if not isinstance(reviewed_by, str) or not reviewed_by.strip():
        raise ValueError("--reviewed-by names who reviewed this content before it is published")
    manifest_path = Path(manifest_path).resolve()
    manifest = json.loads(manifest_path.read_text())
    rows, uploads = publish.prepare(manifest, manifest_path.parent, "https://static.invalid", publish.EXAMPLE_BUCKET)
    assets = {}
    renamed = {}
    for key, path in uploads.items():
        data = path.read_bytes()
        relative = hashed_path(data, path.suffix.lstrip(".").lower())
        assets[relative] = data
        renamed[f"storage://{publish.EXAMPLE_BUCKET}/{key}"] = relative
    incoming = {table: [_project(table, row, renamed) for row in rows["sessions" if table == "course_sessions" else table]]
                for table in TABLES}
    doc = merge(read_catalog(site), incoming)
    if write:
        write_catalog(site, doc, assets)
    return doc


def _project(table, row, renamed):
    out = {}
    for column in COLUMNS[table]:
        value = row.get(column)
        if column in ASSET_COLUMNS and value is not None:
            value = renamed[value]
        out[column] = value
    return out


def merge(current, incoming):
    """A manifest's rows replace the catalog's rows of the same id, and its courses' section lists
    (sessions, chunks, orphaned talks) as publish.py's SQL does. A row without a cover keeps the
    cover it had; a course keeps its first published_at."""
    doc = {table: list(current[table]) for table in TABLES}
    by_id = {table: {row["id"]: row for row in doc[table]} for table in TABLES}
    for table in TABLES:
        for row in incoming[table]:
            old = by_id[table].get(row["id"])
            if old is not None:
                if row.get("cover_asset") is None and "cover_asset" in COLUMNS[table]:
                    row = {**row, "cover_asset": old.get("cover_asset")}
                if table == "courses":
                    row = {**row, "published_at": old.get("published_at")}
            if table == "courses" and not row.get("published_at"):
                row = {**row, "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            by_id[table][row["id"]] = row
    meditation_ids = {m["id"] for m in incoming["meditations"]}
    chunk_ids = {c["id"] for c in incoming["chunks"]}
    for cid, chunk in list(by_id["chunks"].items()):
        if chunk["meditation_id"] in meditation_ids and cid not in chunk_ids:
            del by_id["chunks"][cid]
    course_ids = {c["id"] for c in incoming["courses"]}
    session_ids = {s["id"] for s in incoming["course_sessions"]}
    for sid, session in list(by_id["course_sessions"].items()):
        if session["course_id"] in course_ids and sid not in session_ids:
            del by_id["course_sessions"][sid]
    held = {s["talk_id"] for s in by_id["course_sessions"].values() if s.get("talk_id")}
    for tid in list(by_id["talks"]):
        if tid not in held:
            del by_id["talks"][tid]
    return normalized({"schema": SCHEMA, "catalog": CATALOG, **{t: list(by_id[t].values()) for t in TABLES}})


def unpublish(site, ids, write):
    """Remove content and what only it holds: a course its sessions, their talks and meditations
    (unless another course holds them), a meditation its chunks. A session or chunk id is refused,
    as is an id two tables share, and a meditation or talk a surviving course holds: unpublish that
    course, or name it too."""
    doc = read_catalog(site)
    by_id = {table: {row["id"]: row for row in doc[table]} for table in TABLES}
    for cid in ids:
        tables = [t for t in TABLES if cid in by_id[t]]
        if len(tables) > 1:
            raise ValueError(f"{cid} is in both {' and '.join(tables)}; the catalog cannot tell which you mean")
        if cid in by_id["course_sessions"]:
            raise ValueError(f"{cid} is a course session; unpublish its course, and its sessions go with it")
        if cid in by_id["chunks"]:
            raise ValueError(f"{cid} is a chunk; unpublish its meditation, and its chunks go with it")
        if not tables:
            raise ValueError(f"{cid} is in no catalog table")
    courses = {i for i in ids if i in by_id["courses"]}
    meditations = {i for i in ids if i in by_id["meditations"]}
    for course in courses:
        meditations |= set(by_id["courses"][course].get("meditation_ids") or [])
        del by_id["courses"][course]
    for sid, session in list(by_id["course_sessions"].items()):
        if session["course_id"] in courses:
            del by_id["course_sessions"][sid]
    holders = {}
    for course in by_id["courses"].values():
        for mid in course.get("meditation_ids") or []:
            holders.setdefault(mid, course["id"])
    for session in by_id["course_sessions"].values():
        if session.get("talk_id"):
            holders.setdefault(session["talk_id"], session["course_id"])
    for rid in sorted(i for i in ids if i in holders):
        raise ValueError(f"{rid} is held by course {holders[rid]}; unpublish that course first, or name it too")
    for mid in meditations - set(holders):
        by_id["meditations"].pop(mid, None)
    for cid, chunk in list(by_id["chunks"].items()):
        if chunk["meditation_id"] is not None and chunk["meditation_id"] not in by_id["meditations"]:
            del by_id["chunks"][cid]
    held = {s["talk_id"] for s in by_id["course_sessions"].values() if s.get("talk_id")}
    for tid in list(by_id["talks"]):
        if tid in ids or tid not in held:
            del by_id["talks"][tid]
    doc = normalized({"schema": SCHEMA, "catalog": CATALOG, **{t: list(by_id[t].values()) for t in TABLES}})
    if write:
        write_catalog(site, doc, {})
    return doc


# --- Supabase: the one-time import and the comparison --------------------------------------------

SUPABASE_PAGE = 1000  # PostgREST caps a response at max_rows (backend/supabase/config.toml), whatever the Range asks


def supabase_rows(url, key, table):
    """Every row of a catalog table, as the service role, paged in id order past PostgREST's cap."""
    rows = []
    while True:
        start = len(rows)
        request = Request(f"{url}/rest/v1/{table}?select=*&order=id", headers={
            "apikey": key, "Authorization": f"Bearer {key}", "Range-Unit": "items",
            "Range": f"{start}-{start + SUPABASE_PAGE - 1}",
        })
        with urlopen(request, timeout=120) as response:
            page = json.loads(response.read())
        rows.extend(page)
        if len(page) < SUPABASE_PAGE:
            return rows


def supabase_object(url, key, object_key):
    request = Request(f"{url}/storage/v1/object/{quote(publish.EXAMPLE_BUCKET)}/{object_key}",
                      headers={"apikey": key, "Authorization": f"Bearer {key}"})
    with urlopen(request, timeout=300) as response:
        return response.read()


def relative_of(storage_url):
    """storage://example-content/example/<sha>.<ext> → audio/<sha>.mp3 or covers/<sha>.png, and the object key."""
    match = STORAGE_OBJECT.match(storage_url or "")
    if not match:
        raise ValueError(f"Not a example-content object: {storage_url!r}")
    key, digest, ext = match.groups()
    return (f"audio/{digest}.mp3" if ext == "mp3" else f"covers/{digest}.png"), key


def published_supabase(url, key):
    """The published rows of every catalog table, with asset refs rewritten to relative paths."""
    out = {}
    objects = {}
    for table, remote in SUPABASE_TABLES.items():
        rows = []
        for row in supabase_rows(url, key, remote):
            if row.get("status") != "published":
                continue
            projected = {}
            for column in COLUMNS[table]:
                value = row.get(column)
                if column in ASSET_COLUMNS and value is not None:
                    value, object_key = relative_of(value)
                    objects[value] = object_key
                projected[column] = value
            rows.append(projected)
        out[table] = rows
    return out, objects


def import_supabase(site, url, key, write):
    """Replace the catalog with Supabase's published content and the objects it names, verified by hash."""
    rows, objects = published_supabase(url, key)
    doc = normalized({"schema": SCHEMA, "catalog": CATALOG, **rows})
    problems = validate_catalog(doc)
    if problems:
        raise ValueError("Supabase's published content is not a valid catalog: " + "; ".join(problems))
    if not write:
        return doc
    assets = {}
    for relative, object_key in sorted(objects.items()):
        data = supabase_object(url, key, object_key)
        if hashed_path(data, relative.rsplit(".", 1)[1]) != relative:
            raise ValueError(f"{object_key}: downloaded bytes do not match the sha256 in its name")
        assets[relative] = data
    write_catalog(site, doc, assets)
    return doc


# --- the live site: sync and check -------------------------------------------------------------

def fetch_bytes(url):
    try:
        with urlopen(Request(url), timeout=300) as response:
            return response.read()
    except HTTPError as error:
        raise FetchError(url, error.code) from error


def live_catalog(base_url):
    doc = json.loads(fetch_bytes(f"{base_url}/{CATALOG_FILE}"))
    problems = validate_catalog(doc)
    if problems:
        raise ValueError(f"{base_url}/{CATALOG_FILE} is not a valid catalog: " + "; ".join(problems))
    return doc


def sync_assets(site, base_url):
    """Download every file the local catalog names, and every grace file retained.json lists, that
    the site directory lacks, from the live site. A retained file the site no longer has (it was
    published between two deploys and never went live) is dropped from the list, not an error."""
    site = Path(site)
    wanted = asset_paths(read_catalog(site))
    retained = read_retained(site)
    downloaded = []
    for relative in sorted(wanted | set(retained)):
        if (site / relative).exists():
            continue
        try:
            data = fetch_bytes(f"{base_url}/{relative}")
        except FetchError as error:
            if error.status == 404 and relative not in wanted:
                retained.remove(relative)
                continue
            raise
        if hashed_path(data, relative.rsplit(".", 1)[1]) != relative:
            raise ValueError(f"{base_url}/{relative}: bytes do not match the sha256 in the name")
        (site / relative).parent.mkdir(parents=True, exist_ok=True)
        (site / relative).write_bytes(data)
        downloaded.append(relative)
    if retained != read_retained(site):
        write_retained(site, retained)
    return downloaded


def check_site(base_url, supabase):
    """Problems with the live site: an invalid catalog, an asset that fails to download or whose
    bytes do not match its name, and, with (url, key), any published Supabase row or asset the
    site lacks."""
    try:
        doc = live_catalog(base_url)
    except (ValueError, FetchError, json.JSONDecodeError) as error:
        return [str(error)]
    problems = []
    for relative in sorted(asset_paths(doc)):
        try:
            data = fetch_bytes(f"{base_url}/{relative}")
        except FetchError as error:
            problems.append(str(error))
            continue
        if hashed_path(data, relative.rsplit(".", 1)[1]) != relative:
            problems.append(f"{base_url}/{relative}: sha256 of the bytes differs from the name")
    if supabase:
        problems.extend(compare_with_supabase(doc, *supabase))
    return problems


def compare_with_supabase(doc, url, key):
    """Every published Supabase row must be on the site with the same asset; a draft must not be."""
    problems = []
    site_ids = {table: {row["id"]: row for row in doc[table]} for table in TABLES}
    for table, remote in SUPABASE_TABLES.items():
        for row in supabase_rows(url, key, remote):
            on_site = site_ids[table].get(row["id"])
            if row.get("status") == "published":
                if on_site is None:
                    problems.append(f"{remote} {row['id']} is published in Supabase but not on the site")
                    continue
                for column in ASSET_COLUMNS:
                    if row.get(column) and relative_of(row[column])[0] != on_site.get(column):
                        problems.append(f"{remote} {row['id']}: {column} differs from the site")
            elif on_site is not None:
                problems.append(f"{remote} {row['id']} is a draft in Supabase but is on the site")
    return problems


# --- CLI --------------------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site-dir", type=Path, default=DEFAULT_SITE_DIR)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="where the site is served")
    sub = parser.add_subparsers(dest="command", required=True)
    pub = sub.add_parser("publish")
    pub.add_argument("manifest", type=Path)
    pub.add_argument("--reviewed-by", required=True, help="who reviewed the content being published")
    pub.add_argument("--write", action="store_true")
    unp = sub.add_parser("unpublish")
    unp.add_argument("ids", nargs="+")
    unp.add_argument("--write", action="store_true")
    imp = sub.add_parser("import-supabase")
    imp.add_argument("--write", action="store_true")
    sub.add_parser("sync")
    chk = sub.add_parser("check")
    chk.add_argument("--supabase", action="store_true", help="also compare with the published Supabase rows")
    args = parser.parse_args(argv)
    base_url = args.base_url.rstrip("/")
    if args.command == "publish":
        doc = publish_manifest(args.site_dir, args.manifest, args.reviewed_by, args.write)
        report(doc, args.write, f"reviewed by {args.reviewed_by}")
    elif args.command == "unpublish":
        doc = unpublish(args.site_dir, args.ids, args.write)
        report(doc, args.write, "unpublished " + ", ".join(args.ids))
    elif args.command == "import-supabase":
        url, key = supabase_env()
        doc = import_supabase(args.site_dir, url, key, args.write)
        report(doc, args.write, f"imported from {url}")
    elif args.command == "sync":
        for relative in sync_assets(args.site_dir, base_url):
            print(f"fetched {relative}")
        print("Site directory holds every file the catalog names.")
    elif args.command == "check":
        supabase = supabase_env() if args.supabase else None
        problems = check_site(base_url, supabase)
        for problem in problems:
            print(problem)
        print(f"{base_url}: {'OK' if not problems else f'{len(problems)} problem(s)'}")
        return 1 if problems else 0
    return 0


def supabase_env():
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url.startswith("https://") or not key:
        raise ValueError("Set SUPABASE_URL (https) and SUPABASE_SERVICE_ROLE_KEY")
    return url, key


def report(doc, written, note):
    counts = ", ".join(f"{len(doc[t])} {t}" for t in TABLES)
    print(f"{'Wrote' if written else 'Would write'} catalog.json ({counts}); {note}.")
    if not written:
        print("Dry run only. --write applies it.")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, FetchError) as error:
        print(f"static catalog failed: {error}", file=sys.stderr)
        sys.exit(1)
