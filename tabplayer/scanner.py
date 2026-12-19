"""Background indexing of song folders into the catalog. Metadata only: scanning
never extracts audio, artwork or notes."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from .basstab import basstab_metadata
from .paths import canonical, identity
from .projects import Link, sha256
from .rocksmith import rocksmith_metadata
from .tonelib import tonelib_metadata

INDEX_VERSION = 3  # 2: release years, 3: tuning pitches
READERS = {".basstab": basstab_metadata, ".song": tonelib_metadata, ".psarc": rocksmith_metadata}
PERSONAL_ROOT = 0  # A root of our own, for edited songs whose original file is gone.
EXCLUDED = {".git", ".cache", ".data", ".tools", ".venv", "node_modules", "$recycle.bin", "system volume information"}
RESCAN_SECONDS = 300
BATCH_FILES = 64
BATCH_MEMBERSHIPS = 512
BATCH_SECONDS = 1.0


def is_song_file(name: str) -> bool:
    """BassTab projects, ToneLib songs and Windows Rocksmith archives. Mac archives (_m.psarc)
    carry no Windows charts, so they would only list unplayable duplicates."""
    name = name.lower()
    return name.endswith(tuple(READERS)) and not name.endswith("_m.psarc")


def read_metadata(path: Path) -> list[dict]:
    """The catalog records for every playable song in one file."""
    return READERS[path.suffix.lower()](path)


def text(value) -> str:
    """Manifests are third-party JSON: names can be null or numbers."""
    return value if isinstance(value, str) else "" if value is None else str(value)


def release_year(value) -> int | None:
    """A plausible four-digit year, or None. Manifests store it as a number,
    a string, or not at all (0 in some custom songs)."""
    try:
        year = int(str(value).strip()[:4]) if value is not None else 0
    except ValueError:
        return None
    return year if 1000 <= year <= 2999 else None


def tuning_sort(pitches) -> str | None:
    """Orders tunings by pitch, lowest string first: a five-string bass
    before a four-string one, B standard before drop D before E standard.
    Identical tunings group together."""
    try:
        return " ".join(f"{int(pitch):03d}" for pitch in pitches) or None
    except (TypeError, ValueError):
        return None


def created_time(stamp: os.stat_result) -> int:
    """When a file was made, in seconds since 1970: its creation time, or its last
    change when that is earlier. A file copied from elsewhere is created anew but
    keeps its change time. Systems that record no creation time give the last change."""
    return int(min(getattr(stamp, "st_birthtime", stamp.st_mtime), stamp.st_mtime))


def search_row(song_id: str) -> int:
    """A song's row in the search index. Finding it by id instead would scan
    the whole index for every song that is indexed again."""
    return int(song_id[:15], 16)


class Batch:
    """Catalog writes collected during a scan and committed together."""

    def __init__(self):
        self.files, self.memberships, self.created, self.started = [], [], [], time.monotonic()

    def due(self) -> bool:
        if len(self.files) >= BATCH_FILES or len(self.memberships) + len(self.created) >= BATCH_MEMBERSHIPS:
            return True
        return bool(self.files or self.memberships or self.created) and time.monotonic() - self.started > BATCH_SECONDS

    def clear(self):
        self.files.clear()
        self.memberships.clear()
        self.created.clear()
        self.started = time.monotonic()


class Scanner:
    def __init__(self, library):
        self.library = library
        self.wake, self.closed, self.interactive = threading.Event(), threading.Event(), threading.Event()
        self.state_lock = threading.Lock()
        self.progress = dict(scanning=False, checked=0, indexed=0, current="", error="", elapsed=0)

    def start(self):
        threading.Thread(target=self._run, name="library-index", daemon=True).start()
        self.wake.set()

    def close(self):
        self.closed.set()
        self.wake.set()

    def snapshot(self) -> dict:
        with self.state_lock:
            return dict(self.progress)

    def _run(self):
        while not self.closed.is_set():
            self.wake.wait(RESCAN_SECONDS)  # Reconcile periodically; no watcher dependency.
            self.wake.clear()
            if self.closed.is_set():
                break
            self.scan()

    def scan(self):
        started = time.monotonic()
        with self.state_lock:
            self.progress.update(scanning=True, checked=0, indexed=0, current="", error="")
        try:
            with self.library.connect() as db:
                roots = list(db.execute("SELECT id,path FROM roots WHERE id!=?", (PERSONAL_ROOT,)))
            processed = set()  # Overlapping roots index a shared file once.
            for root in roots:
                self._scan_root(root, processed)
            if not self.closed.is_set():
                self._prune()
                self._list_personal()
        except Exception as error:
            with self.state_lock:
                self.progress["error"] = str(error)
        finally:
            with self.state_lock:
                self.progress.update(scanning=False, current="", elapsed=round(time.monotonic() - started, 3))

    def _prune(self):
        """Forget files that no folder contains any more (a removed folder or
        a deleted file). Nothing listed changes. Favorites are kept, so they
        return if the song does."""
        unlisted = "NOT IN (SELECT file FROM root_files)"
        with self.library.connect() as db:
            songs = db.execute(f"SELECT id FROM songs WHERE file {unlisted}").fetchall()
            db.executemany("DELETE FROM song_search WHERE rowid=?", [(search_row(song_id),) for (song_id,) in songs])
            db.execute(f"DELETE FROM songs WHERE file {unlisted}")
            db.execute(f"DELETE FROM files WHERE id {unlisted}")

    def _list_personal(self):
        """Keep songs with a personal copy in the library when their own file is
        gone. A file that only moved is recognised by its contents; otherwise
        the copy is listed under the song's id, so it stays a favorite."""
        links = self.library.projects.links() if self.library.projects is not None else {}
        with self.library.connect() as db:
            listed = {row[0] for row in db.execute(
                "SELECT s.id FROM songs s WHERE EXISTS(SELECT 1 FROM root_files WHERE file=s.file AND root!=?)",
                (PERSONAL_ROOT,))}
            shown = {row[0] for row in db.execute("SELECT s.id FROM songs s JOIN root_files r ON r.file=s.file "
                                                  "WHERE r.root=?", (PERSONAL_ROOT,))}
        missing = {}
        for song_id, link in links.items():
            if song_id not in listed and not self._follow_moved_file(link, listed, links):
                missing[song_id] = link
        if missing.keys() == shown:
            return
        with self.library.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            gone = db.execute("SELECT file FROM root_files WHERE root=?", (PERSONAL_ROOT,)).fetchall()
            for (file_id,) in gone:
                for (song_id,) in db.execute("SELECT id FROM songs WHERE file=?", (file_id,)).fetchall():
                    self._forget(db, song_id)
            db.execute("DELETE FROM root_files WHERE root=?", (PERSONAL_ROOT,))
            db.execute("INSERT OR IGNORE INTO roots(id,path) VALUES (?,?)",
                       (PERSONAL_ROOT, canonical(self.library.projects.root)))
            for song_id, link in missing.items():
                path = canonical(link.project)
                file_id, stat = identity(path), link.project.stat()
                records = [dict(record, song_id=song_id) for record in basstab_metadata(link.project)]
                self._replace(db, dict(id=file_id, path=path, size=stat.st_size, mtime=stat.st_mtime_ns,
                                       created=created_time(stat), name=link.project.stem), records, "")
                db.execute("INSERT OR IGNORE INTO root_files(root,file,present) VALUES (?,?,1)", (PERSONAL_ROOT, file_id))
            self.library.bump_revision(db)

    def _follow_moved_file(self, link: Link, listed: set, links: dict) -> bool:
        """Reattach a copy to the same file at a new place, with its favorite."""
        with self.library.connect() as db:
            rows = db.execute("SELECT s.id,f.path FROM songs s JOIN files f ON s.file=f.id WHERE f.size=? "
                              "AND json_extract(s.metadata,'$.selector')=?", (link.data["size"], link.data["selector"])).fetchall()
        for row in rows:
            if row["id"] not in listed or row["id"] in links:
                continue
            try:
                if sha256(Path(row["path"])) != link.data["sha256"]:
                    continue
                source = self.library.locate(row["id"])
                self.library.projects.relink(link, source)
            except OSError:
                continue
            with self.library.connect() as db:
                if db.execute("DELETE FROM favorites WHERE song=?", (link.data["source"],)).rowcount:
                    db.execute("INSERT OR IGNORE INTO favorites(song) VALUES (?)", (row["id"],))
                self.library.bump_revision(db)
            return True
        return False

    @staticmethod
    def _forget(db, song_id: str):
        db.execute("DELETE FROM song_search WHERE rowid=?", (search_row(song_id),))
        db.execute("DELETE FROM songs WHERE id=?", (song_id,))

    def _scan_root(self, root, processed: set):
        """Reconcile one folder. The revision only moves when something
        changed, so a scan that finds nothing new writes nothing at all."""
        path = Path(root["path"])
        if not path.is_dir():
            with self.library.connect() as db:
                lost = db.execute("UPDATE roots SET available=0,error='Folder is unavailable' "
                                  "WHERE id=? AND available!=0", (root["id"],)).rowcount
                lost += db.execute("UPDATE root_files SET present=0 WHERE root=? AND present!=0", (root["id"],)).rowcount
                if lost:
                    self.library.bump_revision(db)
            return
        with self.library.connect() as db:
            known = {r["path"]: dict(r) for r in db.execute("SELECT * FROM files")}
            members = {r["file"]: r["present"] for r in
                       db.execute("SELECT file,present FROM root_files WHERE root=?", (root["id"],))}
        seen, batch, walk_errors = set(), Batch(), []
        for source in self._song_files(path, walk_errors):
            if self.closed.is_set():
                return
            while self.interactive.is_set() and not self.closed.wait(.05):
                pass
            try:
                stamp = source.stat()
                # os.walk starts at an already canonical root. Avoid an extra
                # filesystem resolution of every unchanged archive.
                full = os.path.normcase(str(source))
                file_id = identity(full)
                seen.add(file_id)
                if full not in processed:
                    previous = known.get(full)
                    current = (stamp.st_size, stamp.st_mtime_ns, INDEX_VERSION)
                    if previous is None or (previous["size"], previous["mtime"], previous["version"]) != current:
                        batch.files.append(self._read(source, full, file_id, stamp))
                    elif previous["created"] != created_time(stamp):
                        # Catalogs from before creation dates get them without reading files again.
                        batch.created.append((created_time(stamp), file_id))
                    processed.add(full)
                    with self.state_lock:
                        self.progress["checked"] += 1
                        self.progress["current"] = source.name
                if not members.get(file_id):
                    batch.memberships.append((root["id"], file_id))
                    members[file_id] = 1
            except OSError as error:
                walk_errors.append(error)
            if batch.due():
                self._commit(batch)
        self._commit(batch)
        with self.library.connect() as db:
            # Never declare files removed after a partial/inaccessible traversal.
            gone = [] if walk_errors else [(root["id"], file) for file in members.keys() - seen]
            db.executemany("DELETE FROM root_files WHERE root=? AND file=?", gone)
            error = str(walk_errors[0]) if walk_errors else ""
            updated = db.execute("UPDATE roots SET available=1,error=? WHERE id=? AND (available!=1 OR error!=?)",
                                 (error, root["id"], error)).rowcount
            if gone or updated:
                self.library.bump_revision(db)

    @staticmethod
    def _song_files(path: Path, walk_errors: list):
        """Song archives below a folder, without following links."""
        for folder, dirs, names in os.walk(path, onerror=walk_errors.append, followlinks=False):
            dirs[:] = [d for d in dirs if d.lower() not in EXCLUDED and not d.lower().endswith(".review")
                       and not (Path(folder) / d).is_symlink()]
            for name in names:
                source = Path(folder) / name
                if is_song_file(name) and not source.is_symlink():
                    yield source

    def _read(self, source: Path, full: str, file_id: str, stamp) -> dict:
        """What to store for a new or changed file. Its `records` are None
        when the file could not be read at all."""
        entry = dict(id=file_id, path=full, size=stamp.st_size, mtime=stamp.st_mtime_ns, created=created_time(stamp),
                     name=source.stem, error="")
        try:
            entry["records"] = read_metadata(source)
            if not entry["records"]:
                entry["error"] = "No supported bass arrangement"
        except OSError as failure:
            # A locked, syncing or briefly unreachable file says nothing about
            # its contents. Keep what is known and read it again on the next scan.
            return dict(entry, records=None, error=str(failure)[:300] or "Could not read the file")
        except Exception as failure:
            entry.update(records=[], error=str(failure)[:300] or "Could not read metadata")
        with self.state_lock:
            self.progress["indexed"] += 1
        return entry

    def _commit(self, batch: Batch):
        if batch.files or batch.memberships or batch.created:
            with self.library.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                changed = bool(batch.memberships or batch.created)
                for entry in batch.files:
                    changed |= self._write(db, entry)
                db.executemany("UPDATE files SET created=? WHERE id=?", batch.created)
                for root, file in batch.memberships:
                    # A root can be removed while its scan is still in progress.
                    if db.execute("SELECT 1 FROM roots WHERE id=?", (root,)).fetchone():
                        db.execute("INSERT INTO root_files(root,file,present) VALUES (?,?,1) "
                                   "ON CONFLICT(root,file) DO UPDATE SET present=1", (root, file))
                if changed:
                    self.library.bump_revision(db)
        batch.clear()

    def _write(self, db, entry: dict) -> bool:
        """Store one file's result. Returns whether the catalog changed."""
        if entry["records"] is None:
            # The stored size/mtime never match a real file (or stay at their
            # older values), so the next scan retries without the file changing.
            return db.execute("INSERT INTO files(id,path,size,mtime,version,error) VALUES (?,?,-1,-1,?,?) "
                              "ON CONFLICT(id) DO UPDATE SET error=excluded.error WHERE error!=excluded.error",
                              (entry["id"], entry["path"], INDEX_VERSION, entry["error"])).rowcount > 0
        db.execute("SAVEPOINT file")
        try:
            self._replace(db, entry, entry["records"], entry["error"])
        except sqlite3.OperationalError:
            raise  # The catalog itself is unavailable; this is not the file's fault.
        except Exception as failure:
            # One odd manifest must never stop the files after it being indexed.
            db.execute("ROLLBACK TO file")
            self._replace(db, entry, [], str(failure)[:300] or "Could not store metadata")
        db.execute("RELEASE file")
        return True

    @staticmethod
    def _replace(db, entry: dict, records: list[dict], error: str):
        file_id = entry["id"]
        db.execute("INSERT INTO files(id,path,size,mtime,created,version,error) VALUES (?,?,?,?,?,?,?) "
                   "ON CONFLICT(id) DO UPDATE SET size=excluded.size,mtime=excluded.mtime,"
                   "created=excluded.created,version=excluded.version,error=excluded.error",
                   (file_id, entry["path"], entry["size"], entry["mtime"], entry["created"], INDEX_VERSION, error))
        # Song ids are stable per file and arrangement, so favorites (kept
        # in their own table) reattach when a song is indexed again.
        old = db.execute("SELECT id FROM songs WHERE file=?", (file_id,)).fetchall()
        db.executemany("DELETE FROM song_search WHERE rowid=?", [(search_row(song_id),) for (song_id,) in old])
        db.execute("DELETE FROM songs WHERE file=?", (file_id,))
        for record in records:
            record = dict(record, selector=text(record["selector"]), title=text(record["title"]) or entry["name"],
                          artist=text(record["artist"]), album=text(record["album"]),
                          year=release_year(record.get("year")), pitches=record.get("pitches"))
            song_id = record.pop("song_id", None) or identity(file_id + record["selector"])
            if db.execute("SELECT 1 FROM songs s JOIN root_files r ON r.file=s.file WHERE s.id=? AND r.root=?",
                          (song_id, PERSONAL_ROOT)).fetchone():
                Scanner._forget(db, song_id)  # A personal copy stood in for this file.
            db.execute("INSERT INTO songs(id,file,title,artist,album,year,duration,tuning,format,title_sort,artist_sort,"
                       "tuning_sort,metadata) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (song_id, file_id, record["title"], record["artist"], record["album"], record["year"], record["duration"],
                        json.dumps(record["tuning"]), record["format"], record["title"].casefold(),
                        record["artist"].casefold(), tuning_sort(record["pitches"] or ()), json.dumps(record)))
            words = " ".join([record["title"], record["artist"], record["album"], str(record["year"] or ""),
                              "".join(record["tuning"])])
            db.execute("INSERT INTO song_search(rowid,id,words) VALUES (?,?,?)", (search_row(song_id), song_id, words))
