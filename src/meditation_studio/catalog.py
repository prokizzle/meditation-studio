#!/usr/bin/env python3
"""A catalog as a plain folder: catalog.json plus the content-hash-named audio and covers it names.

The folder (CatalogSettings.catalog_dir) holds catalog.json, audio/<sha256>.mp3 and
covers/<sha256>.png. A player reads catalog.json and resolves each relative path against the
catalog's URL. Everything in the folder is public and published: there is no draft stage here.
Review a manifest's audio before writing it. The format is frozen at schema 1: docs/FORMATS.md.

  python -m meditation_studio.catalog --catalog-dir DIR --id-prefix demo- publish manifest.json \\
      --reviewed-by "<who reviewed>" [--write]
  python -m meditation_studio.catalog --catalog-dir DIR --id-prefix demo- unpublish demo-course-id [--write]
  python -m meditation_studio.catalog --catalog-dir DIR --id-prefix demo- --base-url URL sync
  python -m meditation_studio.catalog --catalog-dir DIR --id-prefix demo- --base-url URL check

Without --write, publish and unpublish print what they would do and write nothing. A file the
catalog no longer names survives one more write, so a listener who read the previous catalog this
run still plays, and is deleted on the write after that. Those files are listed in retained.json,
kept beside catalog.json, so `sync` on a clean checkout restores them too. To make unpublished audio
unreachable at once, make a second write (any publish or unpublish) before the deploy.
"""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from meditation_studio.manifest import hashed_path, prepare

SCHEMA = 1
CATALOG_FILE = "catalog.json"
RETAINED_FILE = "retained.json"  # the files kept one write past the catalog naming them (sorted list)
FETCH_TIMEOUT_SECONDS = 300
TABLES = ("meditations", "chunks", "courses", "talks", "course_sessions")
# The columns a player reads, minus status, which is implied, and minus a chunk's text, which a
# player never reads and which stays out of a public file.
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
ID_PREFIX = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*-")


@dataclass(frozen=True)
class CatalogSettings:
    """Where a catalog lives and what its ids start with: the one setting every operation takes."""
    catalog_dir: Path
    id_prefix: str
    base_url: str | None = None

    def __post_init__(self):
        if not isinstance(self.id_prefix, str) or not ID_PREFIX.fullmatch(self.id_prefix):
            raise ValueError(f"Invalid id prefix: {self.id_prefix!r} (lower-case words joined and ended by hyphens, "
                             f"such as demo-)")
        object.__setattr__(self, "catalog_dir", Path(self.catalog_dir))
        if self.base_url is not None:
            object.__setattr__(self, "base_url", self.base_url.rstrip("/"))

    @property
    def name(self):
        """The catalog's name in catalog.json: the id prefix without its closing hyphen."""
        return self.id_prefix[:-1]


class FetchError(Exception):
    def __init__(self, url, status):
        super().__init__(f"{url}: HTTP {status}")
        self.url, self.status = url, status


# --- the catalog document ---------------------------------------------------------------------

def empty_catalog(settings):
    return {"schema": SCHEMA, "catalog": settings.name, "generated_at": None, **{t: [] for t in TABLES}}


def read_catalog(settings):
    path = settings.catalog_dir / CATALOG_FILE
    if not path.exists():
        return empty_catalog(settings)
    doc = json.loads(path.read_text())
    problems = validate_catalog(doc, settings)
    if problems:
        raise ValueError(f"{path} is not a valid catalog: " + "; ".join(problems))
    return doc


def normalized(settings, doc):
    """Rows sorted and projected to the player's columns, with a fresh generated_at."""
    out = {"schema": SCHEMA, "catalog": settings.name,
           "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    for table in TABLES:
        rows = [{c: row.get(c) for c in COLUMNS[table]} for row in doc[table]]
        out[table] = sorted(rows, key=SORT_KEYS.get(table, lambda r: r["id"]))
    return out


def asset_paths(doc):
    """Every relative asset path a catalog names."""
    return {row[c] for table in TABLES for row in doc[table] for c in ASSET_COLUMNS if row.get(c)}


def validate_catalog(doc, settings):
    """Problems with a catalog document: shape, path forms, and references between its rows."""
    problems = []
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return [f"schema must be {SCHEMA}"]
    if doc.get("catalog") != settings.name:
        problems.append(f"catalog must be {settings.name!r}")
    for table in TABLES:
        if not isinstance(doc.get(table), list):
            problems.append(f"{table} must be a list")
    if problems:
        return problems
    ids = {table: {row.get("id") for row in doc[table]} for table in TABLES}
    for table in TABLES:
        for row in doc[table]:
            problems.extend(_row_problems(table, row, ids, settings.id_prefix))
    for table in TABLES:
        if len(ids[table]) != len(doc[table]):
            problems.append(f"{table}: duplicate ids")
    return problems


def _row_problems(table, row, ids, id_prefix):
    problems = []
    rid = row.get("id")
    if not isinstance(rid, str) or not re.fullmatch(re.escape(id_prefix) + r"[a-z0-9-]+", rid):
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


# --- writing the folder --------------------------------------------------------------------------

def _catalog_text(doc):
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def _retained_text(retained):
    return json.dumps(sorted(retained), indent=2) + "\n"


def _read_text(path):
    return path.read_text() if path.exists() else None


def plan_write(settings, doc, assets):
    """What writing `doc` and `assets` would do, changing nothing: the files to write (only those
    whose bytes differ from what is on disk), the files to delete, and the new retained list.
    Refuses a catalog that is invalid, or that names a file neither on disk nor in `assets`."""
    site = settings.catalog_dir
    problems = validate_catalog(doc, settings)
    if problems:
        raise ValueError("Refusing to write an invalid catalog: " + "; ".join(problems))
    wanted = asset_paths(doc)
    missing = sorted(p for p in wanted if p not in assets and not (site / p).exists())
    if missing:
        raise ValueError("Catalog names files not in the catalog folder; run sync first: " + ", ".join(missing))
    retained = sorted(_named_by_current_catalog(settings) - wanted)
    to_write = sorted(p for p, data in assets.items() if not (site / p).exists() or (site / p).read_bytes() != data)
    if _read_text(site / CATALOG_FILE) != _catalog_text(doc):
        to_write.append(CATALOG_FILE)
    if _read_text(site / RETAINED_FILE) != _retained_text(retained):
        to_write.append(RETAINED_FILE)
    keep = wanted | set(retained)
    to_delete = sorted(f"{folder}/{path.name}" for folder in ("audio", "covers") if (site / folder).is_dir()
                       for path in (site / folder).iterdir() if f"{folder}/{path.name}" not in keep)
    return {"write": to_write, "delete": to_delete, "retained": retained}


def write_catalog(settings, doc, assets):
    """Write catalog.json and the assets it names. A file neither this catalog nor the one it
    replaces names is deleted (the one-write grace the module doc describes). Refuses, before it
    changes anything, a catalog that names a file neither on disk nor in `assets`. Returns the
    plan it carried out: {"write": [...], "delete": [...], "retained": [...]}."""
    plan = plan_write(settings, doc, assets)
    site = settings.catalog_dir
    for folder in ("audio", "covers"):
        (site / folder).mkdir(parents=True, exist_ok=True)
    for relative in plan["write"]:
        if relative in assets:
            (site / relative).write_bytes(assets[relative])
    for relative in plan["delete"]:
        (site / relative).unlink()
    if CATALOG_FILE in plan["write"]:
        (site / CATALOG_FILE).write_text(_catalog_text(doc))
    if RETAINED_FILE in plan["write"]:
        (site / RETAINED_FILE).write_text(_retained_text(plan["retained"]))
    return plan


def read_retained(settings):
    """The grace files retained.json lists, or none."""
    path = settings.catalog_dir / RETAINED_FILE
    if not path.exists():
        return []
    listed = json.loads(path.read_text())
    if not isinstance(listed, list) or not all(AUDIO_PATH.match(p) or COVER_PATH.match(p) for p in listed):
        raise ValueError(f"{path} must be a list of audio/<sha256>.mp3 and covers/<sha256>.png paths")
    return sorted(listed)


def _named_by_current_catalog(settings):
    """The asset paths the catalog.json being replaced names, or none when there is no usable one."""
    path = settings.catalog_dir / CATALOG_FILE
    if not path.exists():
        return set()
    try:
        doc = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    if validate_catalog(doc, settings):
        return set()
    return asset_paths(doc)


def _content(doc):
    return {k: v for k, v in doc.items() if k != "generated_at"}


def _keep_stamp(current, doc):
    """A catalog whose content did not change keeps its generated_at, so a repeat write is a no-op."""
    if current.get("generated_at") and _content(current) == _content(doc):
        return {**doc, "generated_at": current["generated_at"]}
    return doc


def _diff(current, doc):
    """The ids added to, changed in and removed from a catalog, across its tables."""
    old = {(t, r["id"]): r for t in TABLES for r in current[t]}
    new = {(t, r["id"]): r for t in TABLES for r in doc[t]}
    return {
        "added": sorted({k[1] for k in new if k not in old}),
        "changed": sorted({k[1] for k in new if k in old and new[k] != old[k]}),
        "removed": sorted({k[1] for k in old if k not in new}),
    }


def _report(settings, current, doc, assets, write):
    plan = write_catalog(settings, doc, assets) if write else plan_write(settings, doc, assets)
    return {"written": write, "catalog": doc, **_diff(current, doc),
            "files_written": plan["write"], "files_deleted": plan["delete"]}


# --- publish and unpublish ---------------------------------------------------------------------

def publish_manifest(settings, manifest_path, reviewed_by, write):
    """Validate a manifest with manifest.prepare and merge it into the catalog. Returns a report:
    the ids added, changed and removed, the files written or deleted (or that would be, when
    `write` is false: a dry run changes nothing) and the resulting catalog."""
    if not isinstance(reviewed_by, str) or not reviewed_by.strip():
        raise ValueError("--reviewed-by names who reviewed this content before it is published")
    manifest_path = Path(manifest_path).resolve()
    manifest = json.loads(manifest_path.read_text())
    rows, files = prepare(manifest, manifest_path.parent, settings.id_prefix)
    assets = {relative: path.read_bytes() for relative, path in files.items()}
    incoming = {table: [_project(table, row) for row in rows["sessions" if table == "course_sessions" else table]]
                for table in TABLES}
    current = read_catalog(settings)
    doc = _keep_stamp(current, merge(settings, current, incoming))
    return {**_report(settings, current, doc, assets, write), "reviewed_by": reviewed_by}


def _project(table, row):
    return {column: row.get(column) for column in COLUMNS[table]}


def merge(settings, current, incoming):
    """A manifest's rows replace the catalog's rows of the same id, and its courses' section lists
    (sessions, chunks, orphaned talks) are replaced with them. A row without a cover keeps the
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
    return normalized(settings, {t: list(by_id[t].values()) for t in TABLES})


def unpublish(settings, ids, write):
    """Remove content and what only it holds: a course its sessions, their talks and meditations
    (unless another course holds them), a meditation its chunks. A session or chunk id is refused,
    as is an id two tables share, and a meditation or talk a surviving course holds: unpublish that
    course, or name it too. Returns the same report as publish_manifest."""
    current = read_catalog(settings)
    by_id = {table: {row["id"]: row for row in current[table]} for table in TABLES}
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
    doc = _keep_stamp(current, normalized(settings, {t: list(by_id[t].values()) for t in TABLES}))
    return _report(settings, current, doc, {}, write)


# --- the live site: sync and check -------------------------------------------------------------

def _base_url(settings):
    if not settings.base_url:
        raise ValueError("Set base_url (--base-url): where the catalog is served")
    return settings.base_url


def fetch_bytes(url):
    try:
        with urlopen(Request(url), timeout=FETCH_TIMEOUT_SECONDS) as response:
            return response.read()
    except HTTPError as error:
        raise FetchError(url, error.code) from error


def live_catalog(settings):
    base_url = _base_url(settings)
    doc = json.loads(fetch_bytes(f"{base_url}/{CATALOG_FILE}"))
    problems = validate_catalog(doc, settings)
    if problems:
        raise ValueError(f"{base_url}/{CATALOG_FILE} is not a valid catalog: " + "; ".join(problems))
    return doc


def sync_assets(settings):
    """Download every file the local catalog names, and every grace file retained.json lists, that
    the catalog folder lacks, from the served catalog. A retained file the site no longer has (it
    was written between two deploys and never went live) is dropped from the list, not an error."""
    base_url = _base_url(settings)
    site = settings.catalog_dir
    wanted = asset_paths(read_catalog(settings))
    retained = read_retained(settings)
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
    if retained != read_retained(settings):
        (site / RETAINED_FILE).write_text(_retained_text(retained))
    return downloaded


def check(settings):
    """Problems with the served catalog: an invalid catalog, an asset that fails to download or
    whose bytes do not match its name. Needs settings.base_url."""
    base_url = _base_url(settings)
    try:
        doc = live_catalog(settings)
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
    return problems


# --- CLI --------------------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog-dir", type=Path, required=True, help="the catalog folder")
    parser.add_argument("--id-prefix", required=True, help="what every content id starts with, such as demo-")
    parser.add_argument("--base-url", help="where the catalog is served (sync and check)")
    sub = parser.add_subparsers(dest="command", required=True)
    pub = sub.add_parser("publish")
    pub.add_argument("manifest", type=Path)
    pub.add_argument("--reviewed-by", required=True, help="who reviewed the content being published")
    pub.add_argument("--write", action="store_true")
    unp = sub.add_parser("unpublish")
    unp.add_argument("ids", nargs="+")
    unp.add_argument("--write", action="store_true")
    sub.add_parser("sync")
    sub.add_parser("check")
    args = parser.parse_args(argv)
    settings = CatalogSettings(args.catalog_dir, args.id_prefix, args.base_url)
    if args.command == "publish":
        result = publish_manifest(settings, args.manifest, args.reviewed_by, args.write)
        report(result, f"reviewed by {args.reviewed_by}")
    elif args.command == "unpublish":
        report(unpublish(settings, args.ids, args.write), "unpublished " + ", ".join(args.ids))
    elif args.command == "sync":
        for relative in sync_assets(settings):
            print(f"fetched {relative}")
        print("Catalog folder holds every file the catalog names.")
    elif args.command == "check":
        problems = check(settings)
        for problem in problems:
            print(problem)
        print(f"{settings.base_url}: {'OK' if not problems else f'{len(problems)} problem(s)'}")
        return 1 if problems else 0
    return 0


def report(result, note):
    doc, written = result["catalog"], result["written"]
    counts = ", ".join(f"{len(doc[t])} {t}" for t in TABLES)
    print(f"{'Wrote' if written else 'Would write'} catalog.json ({counts}); {note}.")
    for key in ("added", "changed", "removed"):
        if result[key]:
            print(f"  {key}: {', '.join(result[key])}")
    for key in ("files_written", "files_deleted"):
        for relative in result[key]:
            print(f"  {key.replace('_', ' ')}: {relative}")
    if not written:
        print("Dry run only. --write applies it.")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, FetchError) as error:
        print(f"catalog failed: {error}", file=sys.stderr)
        sys.exit(1)
