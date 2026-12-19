"""The persistent song catalog: folders, search, favorites and artwork."""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import threading
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageOps

from .basstab import basstab_metadata
from .chart import ImportFailure
from .favorites import favorite_records, match_favorites
from .media import trim_cache
from .paths import canonical, identity
from .projects import Link, Projects, Source
from .psarc import Psarc
from .scanner import PERSONAL_ROOT, Scanner, search_row

PAGE_LIMIT = 100
MAX_SNAPSHOTS = 12
ARTWORK_BUDGET = 64 * 1024 * 1024
FORMATS = ("BassTab", "Rocksmith 2014", "ToneLib")
# A song is listed while any folder still contains its file.
LISTED = "EXISTS(SELECT 1 FROM root_files WHERE file=s.file)"
SCHEMA = """
  CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
  INSERT OR IGNORE INTO settings VALUES ('revision', 0);
  CREATE TABLE IF NOT EXISTS roots (id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL,
    available INTEGER DEFAULT 1, error TEXT DEFAULT '');
  CREATE TABLE IF NOT EXISTS files (id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL,
    size INTEGER, mtime INTEGER, version INTEGER, error TEXT DEFAULT '', created INTEGER);
  CREATE TABLE IF NOT EXISTS root_files (root INTEGER REFERENCES roots(id) ON DELETE CASCADE,
    file TEXT REFERENCES files(id), seen TEXT, present INTEGER DEFAULT 1, PRIMARY KEY(root,file));
  CREATE INDEX IF NOT EXISTS root_files_file ON root_files(file);
  CREATE TABLE IF NOT EXISTS songs (id TEXT PRIMARY KEY, file TEXT REFERENCES files(id),
    title TEXT, artist TEXT, album TEXT, year INTEGER, duration REAL, tuning TEXT, format TEXT,
    title_sort TEXT, artist_sort TEXT, tuning_sort TEXT, metadata TEXT, prepared TEXT);
  CREATE TABLE IF NOT EXISTS favorites (song TEXT PRIMARY KEY);
  CREATE INDEX IF NOT EXISTS songs_title ON songs(title_sort,id);
  CREATE INDEX IF NOT EXISTS songs_artist ON songs(artist_sort,title_sort,id);
  CREATE INDEX IF NOT EXISTS songs_file ON songs(file);
  CREATE VIRTUAL TABLE IF NOT EXISTS song_search USING fts5(id UNINDEXED, words, prefix='2 3 4');
"""
# Favorites once cascaded with their song row, so a file that briefly failed
# to index lost them. Song ids are stable; keep favorites apart.
DETACH_FAVORITES = """
  CREATE TABLE favorites_kept (song TEXT PRIMARY KEY);
  INSERT INTO favorites_kept SELECT song FROM favorites;
  DROP TABLE favorites;
  ALTER TABLE favorites_kept RENAME TO favorites;
"""
ROW_COLUMNS = f"""s.id,s.title,s.artist,s.album,s.year,s.duration,s.tuning,s.format,
  json_extract(s.metadata,'$.cover') AS cover,f.path,f.size,f.mtime,f.created,
  EXISTS(SELECT 1 FROM root_files WHERE file=s.file AND present=1) AS available,
  EXISTS(SELECT 1 FROM favorites WHERE song=s.id) AS favorite"""
# Library columns that can be sorted. Ties are always broken by artist and
# title, and songs without a known year, tuning or creation date come last either way.
SORTS = {"title": "s.title_sort", "artist": "s.artist_sort", "tuning": "s.tuning_sort",
         "duration": "s.duration", "year": "s.year", "created": "f.created"}
MAY_BE_UNKNOWN = ("tuning", "year", "created")
UNAVAILABLE = dict(title="Unavailable song", artist="", tuning=[], duration=0, available=False)


def media_key(song_id: str, size: int, mtime: int) -> str:
    """Names a song's generated artwork and preview; changes with the file."""
    return identity(song_id + str(size) + str(mtime) + "media-v1")


def personal_source(link: Link) -> dict:
    """What to play for a song whose own file is out of reach: its personal copy."""
    project, song_id = link.project, link.data["source"]
    stat = project.stat()
    return dict(id=song_id, path=str(project), size=stat.st_size, mtime=stat.st_mtime_ns, prepared=None,
                metadata=basstab_metadata(project)[0], source=link.source,
                media_key=media_key(song_id, stat.st_size, stat.st_mtime_ns))


class Library:
    def __init__(self, database: Path, media: Path, projects: Projects | None = None):
        database.parent.mkdir(parents=True, exist_ok=True)
        media.mkdir(parents=True, exist_ok=True)
        self.database, self.media, self.projects = database, media, projects
        self.snapshots = OrderedDict()
        self.snapshot_lock, self.art_lock = threading.Lock(), threading.Semaphore(2)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            if "REFERENCES" in db.execute("SELECT sql FROM sqlite_master WHERE name='favorites'").fetchone()[0]:
                db.executescript(DETACH_FAVORITES)
            if db.execute("PRAGMA user_version").fetchone()[0] < 1:
                # Search rows are now found by a rowid derived from the song id.
                rows = {search_row(r["id"]): (r["id"], r["words"]) for r in db.execute("SELECT id,words FROM song_search")}
                db.execute("DELETE FROM song_search")
                db.executemany("INSERT INTO song_search(rowid,id,words) VALUES (?,?,?)",
                               [(row, *values) for row, values in rows.items()])
                db.execute("PRAGMA user_version=1")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                # Release years. Files are read again (INDEX_VERSION 2) to fill them in.
                if "year" not in {c["name"] for c in db.execute("PRAGMA table_info(songs)")}:
                    db.execute("ALTER TABLE songs ADD COLUMN year INTEGER")
                db.execute("CREATE INDEX IF NOT EXISTS songs_year ON songs(year,artist_sort,title_sort,id)")
                db.execute("PRAGMA user_version=2")
            if db.execute("PRAGMA user_version").fetchone()[0] < 3:
                # Tuning order. Files are read again (INDEX_VERSION 3) to fill it in.
                if "tuning_sort" not in {c["name"] for c in db.execute("PRAGMA table_info(songs)")}:
                    db.execute("ALTER TABLE songs ADD COLUMN tuning_sort TEXT")
                db.execute("PRAGMA user_version=3")
            if db.execute("PRAGMA user_version").fetchone()[0] < 4:
                # When each file was made. The next scan fills it in without reading files again.
                if "created" not in {c["name"] for c in db.execute("PRAGMA table_info(files)")}:
                    db.execute("ALTER TABLE files ADD COLUMN created INTEGER")
                db.execute("PRAGMA user_version=4")
        self.scanner = Scanner(self)
        self.interactive = self.scanner.interactive

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=NORMAL")  # Safe with WAL; avoids a disk flush per commit.
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def bump_revision(db):
        """Tell open library views that their results may be out of date."""
        db.execute("UPDATE settings SET value=value+1 WHERE key='revision'")

    @staticmethod
    def revision(db) -> int:
        return db.execute("SELECT value FROM settings WHERE key='revision'").fetchone()[0]

    # Folders and scanning

    def start(self):
        self.scanner.start()

    def close(self):
        self.scanner.close()

    def scan(self):
        self.scanner.scan()

    def rescan(self):
        self.scanner.wake.set()

    def add_root(self, value: str):
        path = Path(value).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ImportFailure("Choose an existing folder on this computer.")
        if self.projects is not None and Path(canonical(path)).is_relative_to(canonical(self.projects.root)):
            raise ImportFailure("Your personal copies are part of the library already.")
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO roots(path) VALUES (?)", (canonical(path),))
            self.bump_revision(db)
        self.rescan()

    def covers(self, folder: Path) -> bool:
        """Whether songs in ``folder`` are found by one of the library's folders."""
        place = Path(canonical(folder))
        with self.connect() as db:
            roots = [Path(row[0]) for row in db.execute("SELECT path FROM roots WHERE id!=?", (PERSONAL_ROOT,))]
        return any(place.is_relative_to(root) for root in roots)

    def remove_root(self, root: int):
        with self.connect() as db:
            db.execute("DELETE FROM roots WHERE id=?", (root,))
            self.bump_revision(db)
        self.rescan()

    def status(self) -> dict:
        with self.connect() as db:
            roots = [dict(r) for r in db.execute("SELECT * FROM roots WHERE id!=? ORDER BY id", (PERSONAL_ROOT,))]
            count = db.execute(f"SELECT count(*) FROM songs s WHERE {LISTED}").fetchone()[0]
            skipped = db.execute("SELECT count(*) FROM files f WHERE f.error!='' "
                                 "AND EXISTS (SELECT 1 FROM root_files WHERE file=f.id)").fetchone()[0]
            revision = self.revision(db)
        return dict(self.scanner.snapshot(), roots=roots, total=count, skipped=skipped, revision=revision)

    def errors(self) -> list[dict]:
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT path,error FROM files f WHERE error!='' "
                                                "AND EXISTS(SELECT 1 FROM root_files WHERE file=f.id) LIMIT 30")]

    # Favorites

    def set_favorite(self, song_id: str, favorite: bool) -> dict:
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM songs WHERE id=?", (song_id,)).fetchone():
                raise ImportFailure("This song is no longer in the library.")
            change = "INSERT OR IGNORE INTO favorites(song) VALUES (?)" if favorite else "DELETE FROM favorites WHERE song=?"
            if db.execute(change, (song_id,)).rowcount:
                self.bump_revision(db)
            return {"id": song_id, "favorite": bool(favorite), "revision": self.revision(db)}

    def import_favorites(self, content: bytes) -> dict:
        """Mark the songs named by a Rocksmith profile or a JSON song list."""
        records = favorite_records(content)
        with self.connect() as db:
            songs = []
            for row in db.execute(f"SELECT s.id,s.title,s.artist,s.metadata FROM songs s WHERE {LISTED}"):
                metadata = json.loads(row["metadata"])
                songs.append(dict(id=row["id"], title=row["title"], artist=row["artist"],
                                  song_key=metadata.get("song_key", ""), selector=metadata.get("selector", "")))
            matched, unmatched = match_favorites(records, songs)
            added = db.executemany("INSERT OR IGNORE INTO favorites(song) VALUES (?)", [(song_id,) for song_id in matched])
            if added.rowcount > 0:
                self.bump_revision(db)
        return {"matched": len(matched), "unmatched": unmatched, "total": len(records)}

    # Browsing

    def page(self, *, query="", sort="title", descending=False, format="", favorites=False, snapshot="", offset=0,
             limit=PAGE_LIMIT, anchor="", selected="") -> dict:
        """One page of a result list. The first request of a view takes a
        snapshot of the matching ids, so later pages stay in a stable order
        while files are still being indexed. That first page also carries the
        catalog revision its snapshot is at least as new as."""
        offset, limit = max(0, offset), min(PAGE_LIMIT, max(1, limit))
        revision = None
        with self.snapshot_lock:
            ids = self.snapshots.get(snapshot)
            if ids is not None:
                self.snapshots.move_to_end(snapshot)
        if ids is None:
            if snapshot:
                raise ImportFailure("This library view expired. Refresh the list.")
            ids, revision = self._search(query, sort, descending, format, favorites)
            snapshot = uuid.uuid4().hex
            with self.snapshot_lock:
                self.snapshots[snapshot] = ids
                while len(self.snapshots) > MAX_SNAPSHOTS:
                    self.snapshots.popitem(last=False)
        wanted = ids[offset:offset + limit]
        rows = self._rows(wanted + ([selected] if selected in ids and selected not in wanted else []))
        if self.projects is not None:
            copies = self.projects.links()
            for song_id, item in rows.items():
                item["personal"] = song_id in copies
        return dict(snapshot=snapshot, revision=revision, total=len(ids), offset=offset,
                    anchor_index=ids.index(anchor) if anchor in ids else -1,
                    selected_index=ids.index(selected) if selected in ids else -1,
                    selected_item=rows.get(selected),
                    items=[rows.get(i, dict(UNAVAILABLE, id=i)) for i in wanted])

    @staticmethod
    def order(sort: str, descending: bool) -> str:
        sort = sort if sort in SORTS else "title"
        column = SORTS[sort]
        keys = [f"{column} IS NULL"] if sort in MAY_BE_UNKNOWN else []
        keys.append(column + (" DESC" if descending else ""))
        keys += [key for key in ("s.artist_sort", "s.title_sort", "s.id") if key != column]
        return ",".join(keys)

    def _search(self, query: str, sort: str, descending: bool, format: str, favorites: bool) -> tuple[list[str], int]:
        order = self.order(sort, descending)
        where, args = [LISTED], []
        if favorites:
            where.append("EXISTS(SELECT 1 FROM favorites WHERE song=s.id)")
        terms = re.findall(r"\w+", query[:200], flags=re.UNICODE)
        if terms:
            where.append("s.id IN (SELECT id FROM song_search WHERE song_search MATCH ?)")
            args.append(" AND ".join('"' + term + '"*' for term in terms))
        if format in FORMATS:
            where.append("s.format=?")
            args.append(format)
        with self.connect() as db:
            revision = self.revision(db)  # Read first: a change in between only causes one extra reload.
            return [r[0] for r in db.execute(f"SELECT s.id FROM songs s JOIN files f ON s.file=f.id "
                                             f"WHERE {' AND '.join(where)} ORDER BY {order}", args)], revision

    def _rows(self, ids: list[str]) -> dict[str, dict]:
        rows = {}
        if not ids:
            return rows
        marks = ",".join("?" for _ in ids)
        with self.connect() as db:
            for row in db.execute(f"SELECT {ROW_COLUMNS} FROM songs s JOIN files f ON s.file=f.id WHERE s.id IN ({marks})", ids):
                item = dict(row)
                key = media_key(item["id"], item.pop("size"), item.pop("mtime"))
                item["art_url"] = f"/library/art/{item['id']}/{key}.jpg" if item.pop("cover") else None
                item["tuning"] = json.loads(item["tuning"])
                rows[item["id"]] = item
        return rows

    # Playback sources

    def locate(self, song_id: str) -> Source | None:
        """The file and arrangement a listed song stands for, also when it is out of reach."""
        with self.connect() as db:
            row = db.execute("SELECT s.metadata,f.path FROM songs s JOIN files f ON s.file=f.id WHERE s.id=?",
                             (song_id,)).fetchone()
        if row is None:
            return None
        metadata = json.loads(row["metadata"])
        return Source(Path(row["path"]), metadata["selector"], {key: metadata.get(key) for key in ("title", "album", "year")})

    def source(self, song_id: str) -> dict:
        """A song's catalog row, verified against the file as it is now. A song
        with a personal copy stays playable while its own file is unavailable."""
        link = self.projects.find(song_id) if self.projects is not None else None
        try:
            song = self._listed_source(song_id)
        except ImportFailure:
            if link is None:
                raise
            return personal_source(link)
        if link is not None and Path(song["path"]) == Path(canonical(link.project)):
            song["source"] = link.source  # Its own file is gone; the copy is listed instead.
        return song

    def _listed_source(self, song_id: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT s.*,f.path,f.size,f.mtime FROM songs s JOIN files f ON s.file=f.id WHERE s.id=? "
                             "AND EXISTS(SELECT 1 FROM root_files WHERE file=s.file AND present=1)", (song_id,)).fetchone()
        if row is None:
            raise ImportFailure("This song is unavailable. Check its folder and rescan.")
        song = dict(row)
        try:
            stat = Path(song["path"]).stat()
        except OSError:
            raise ImportFailure("This song's folder or file is unavailable.") from None
        if (stat.st_size, stat.st_mtime_ns) != (song["size"], song["mtime"]):
            self.rescan()
            raise ImportFailure("This file changed. The library is updating; try again in a moment.")
        song["metadata"] = json.loads(song["metadata"])
        song["media_key"] = media_key(song["id"], song["size"], song["mtime"])
        return song

    def prepared(self, song: dict, key: str):
        """Remember a song's prepared chart, unless its file changed meanwhile."""
        with self.connect() as db:
            db.execute("UPDATE songs SET prepared=? WHERE id=? AND file IN (SELECT id FROM files WHERE size=? AND mtime=?)",
                       (key, song["id"], song["size"], song["mtime"]))

    def artwork_for(self, song_id: str, key: str) -> Path:
        output = self.media / (key + ".jpg")
        with self.art_lock:
            if output.exists():
                os.utime(output, None)
                return output
            song = self.source(song_id)
            if song["media_key"] != key:
                raise ImportFailure("Artwork changed. Refresh the library.")
            entry = song["metadata"].get("cover")
            if not entry:
                raise ImportFailure("No album artwork")
            data = Psarc(Path(song["path"])).read(entry)
            with Image.open(io.BytesIO(data)) as image:
                image = ImageOps.fit(image.convert("RGB"), (256, 256), method=Image.Resampling.LANCZOS)
                # Two requests may render the same cover; each needs its own file.
                temp = output.with_name(f"{key}.{uuid.uuid4().hex}.tmp")
                try:
                    image.save(temp, format="JPEG", quality=85)
                    temp.replace(output)
                except OSError:
                    if not output.exists():  # Otherwise the other request already published it.
                        raise
                finally:
                    temp.unlink(missing_ok=True)
            trim_cache(self.media, "*.jpg", ARTWORK_BUDGET)
        return output
