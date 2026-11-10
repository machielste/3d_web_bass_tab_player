"""Background indexing of song folders into the catalog. Metadata only: scanning
never extracts audio, artwork or notes."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .paths import identity
from .rocksmith import rocksmith_metadata
from .tonelib import tonelib_metadata

INDEX_VERSION = 1
SONG_SUFFIXES = (".song", ".psarc")
EXCLUDED = {".git", ".cache", ".data", ".tools", ".venv", "node_modules", "$recycle.bin", "system volume information"}
RESCAN_SECONDS = 300
MEMBERSHIP_BATCH = 32


def read_metadata(path: Path) -> list[dict]:
    """The catalog records for every playable song in one file."""
    return rocksmith_metadata(path) if path.suffix.lower() == ".psarc" else tonelib_metadata(path)


def text(value) -> str:
    """Manifests are third-party JSON: names can be null or numbers."""
    return value if isinstance(value, str) else "" if value is None else str(value)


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
                roots = list(db.execute("SELECT id,path FROM roots"))
            processed = set()  # Overlapping roots index a shared file once.
            for root in roots:
                self._scan_root(root, processed)
        except Exception as error:
            with self.state_lock:
                self.progress["error"] = str(error)
        finally:
            with self.state_lock:
                self.progress.update(scanning=False, current="", elapsed=round(time.monotonic() - started, 3))

    def _scan_root(self, root, processed: set):
        path = Path(root["path"])
        if not path.is_dir():
            with self.library.connect() as db:
                db.execute("UPDATE roots SET available=0,error='Folder is unavailable' WHERE id=?", (root["id"],))
                db.execute("UPDATE root_files SET present=0 WHERE root=?", (root["id"],))
                self.library.bump_revision(db)
            return
        with self.library.connect() as db:
            known = {r["path"]: dict(r) for r in db.execute("SELECT * FROM files")}
        token = uuid.uuid4().hex  # Marks the files this pass has seen.
        walk_errors, memberships = [], []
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
                memberships.append((root["id"], file_id, token))
                if full not in processed:
                    previous = known.get(full)
                    current = (stamp.st_size, stamp.st_mtime_ns, INDEX_VERSION)
                    if previous is None or (previous["size"], previous["mtime"], previous["version"]) != current:
                        self._index(source, full, file_id, stamp)
                    processed.add(full)
                    with self.state_lock:
                        self.progress["checked"] += 1
                        self.progress["current"] = source.name
                if len(memberships) >= MEMBERSHIP_BATCH:
                    self._memberships(memberships)
                    memberships.clear()
            except OSError as error:
                walk_errors.append(error)
        self._memberships(memberships)
        with self.library.connect() as db:
            # Never declare files removed after a partial/inaccessible traversal.
            if not walk_errors:
                db.execute("DELETE FROM root_files WHERE root=? AND seen!=?", (root["id"], token))
            error = str(walk_errors[0]) if walk_errors else ""
            db.execute("UPDATE roots SET available=1,error=? WHERE id=?", (error, root["id"]))
            self.library.bump_revision(db)

    @staticmethod
    def _song_files(path: Path, walk_errors: list):
        """Song archives below a folder, without following links."""
        for folder, dirs, names in os.walk(path, onerror=walk_errors.append, followlinks=False):
            dirs[:] = [d for d in dirs if d.lower() not in EXCLUDED and not (Path(folder) / d).is_symlink()]
            for name in names:
                source = Path(folder) / name
                if source.suffix.lower() in SONG_SUFFIXES and not source.is_symlink():
                    yield source

    def _memberships(self, entries: list):
        with self.library.connect() as db:
            # A root can be removed while its scan is still in progress.
            for root, file, seen in entries:
                if db.execute("SELECT 1 FROM roots WHERE id=?", (root,)).fetchone():
                    db.execute("INSERT INTO root_files(root,file,seen,present) VALUES (?,?,?,1) "
                               "ON CONFLICT(root,file) DO UPDATE SET seen=excluded.seen,present=1", (root, file, seen))

    def _index(self, source: Path, full: str, file_id: str, stamp):
        error = ""
        try:
            records = read_metadata(source)
            if not records:
                error = "No supported bass arrangement"
        except OSError as failure:
            # A locked, syncing or briefly unreachable file says nothing about
            # its contents. Keep what is known and read it again on the next scan.
            self._unreadable(full, file_id, str(failure)[:300] or "Could not read the file")
            return
        except Exception as failure:
            records, error = [], str(failure)[:300] or "Could not read metadata"
        try:
            self._store(source, full, file_id, stamp, records, error)
        except sqlite3.OperationalError:
            raise  # The catalog itself is unavailable; this is not the file's fault.
        except Exception as failure:
            # One odd manifest must never stop the files after it being indexed.
            self._store(source, full, file_id, stamp, [], str(failure)[:300] or "Could not store metadata")
        with self.state_lock:
            self.progress["indexed"] += 1

    def _unreadable(self, full: str, file_id: str, error: str):
        with self.library.connect() as db:
            # The stored size/mtime never match a real file (or stay at their
            # older values), so the next scan retries without the file changing.
            db.execute("INSERT INTO files(id,path,size,mtime,version,error) VALUES (?,?,-1,-1,?,?) "
                       "ON CONFLICT(id) DO UPDATE SET error=excluded.error", (file_id, full, INDEX_VERSION, error))
            self.library.bump_revision(db)

    def _store(self, source: Path, full: str, file_id: str, stamp, records: list[dict], error: str):
        with self.library.connect() as db:
            db.execute("INSERT INTO files(id,path,size,mtime,version,error) VALUES (?,?,?,?,?,?) "
                       "ON CONFLICT(id) DO UPDATE SET size=excluded.size,mtime=excluded.mtime,"
                       "version=excluded.version,error=excluded.error",
                       (file_id, full, stamp.st_size, stamp.st_mtime_ns, INDEX_VERSION, error))
            # Song ids are stable per file and arrangement, so favorites (kept
            # in their own table) reattach when a song is indexed again.
            for (song_id,) in db.execute("SELECT id FROM songs WHERE file=?", (file_id,)).fetchall():
                db.execute("DELETE FROM song_search WHERE id=?", (song_id,))
            db.execute("DELETE FROM songs WHERE file=?", (file_id,))
            for record in records:
                record = dict(record, selector=text(record["selector"]), title=text(record["title"]) or source.stem,
                              artist=text(record["artist"]), album=text(record["album"]))
                song_id = identity(file_id + record["selector"])
                db.execute("INSERT INTO songs(id,file,title,artist,album,duration,tuning,format,title_sort,artist_sort,metadata) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (song_id, file_id, record["title"], record["artist"], record["album"], record["duration"],
                            json.dumps(record["tuning"]), record["format"], record["title"].casefold(),
                            record["artist"].casefold(), json.dumps(record)))
                words = " ".join([record["title"], record["artist"], record["album"], "".join(record["tuning"])])
                db.execute("INSERT INTO song_search(id,words) VALUES (?,?)", (song_id, words))
            self.library.bump_revision(db)
