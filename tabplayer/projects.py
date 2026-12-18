"""Personal native copies of library songs, made when a song is first edited.

Each copy has a folder of its own in the player's data::

    .data/projects/<project id>/
      Song.basstab              version 1: the chart and recording as they were
      Song.basstab.review/      comments and revisions
      link.json                 which library song it belongs to

The link is written with the copy, so a folder is never half of either. It
names the library entry (its id stays the same, and with it the favorite) and
the exact file the copy was made from. The original file is only read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .paths import canonical, identity

LINK = "link.json"
STAGING_PREFIX = ".making-"
UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(frozen=True)
class Source:
    """One arrangement of one file: what a library entry stands for."""

    path: Path
    selector: str = ""
    details: dict = field(default_factory=dict, compare=False)  # Title, album and year.

    @property
    def title(self) -> str:
        return self.details.get("title") or self.path.stem

    @property
    def id(self) -> str:
        """The same id the library gives this song."""
        return identity(identity(canonical(self.path)) + self.selector)


@dataclass(frozen=True)
class Link:
    folder: Path
    data: dict

    @property
    def project(self) -> Path:
        return self.folder / self.data["project"]

    @property
    def source(self) -> Source:
        """The library song this copy belongs to."""
        return Source(Path(self.data["path"]), self.data["selector"])

    def matches_file(self, path: Path) -> bool:
        """Whether a file still holds what the copy was made from."""
        try:
            stat = path.stat()
        except OSError:
            return False
        if stat.st_size != self.data["size"]:
            return False
        return stat.st_mtime_ns == self.data["mtime_ns"] or sha256(path) == self.data["sha256"]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_name(title: str) -> str:
    """A title as a file name on any system."""
    name = UNSAFE.sub("_", title).strip(" .")[:80].strip(" .")
    return name or "Song"


def rename(staging: Path, folder: Path):
    """Virus scanners briefly hold new files open, which blocks a rename on Windows."""
    for attempt in range(40):
        try:
            return os.rename(staging, folder)
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(.05)


class Projects:
    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.RLock()
        self._links: dict[str, Link] | None = None

    def links(self) -> dict[str, Link]:
        """Every personal copy by the id of its library song."""
        with self.lock:
            if self._links is None:
                self._links = {}
                for file in self.root.glob(f"*/{LINK}"):
                    try:
                        link = Link(file.parent, json.loads(file.read_text(encoding="utf-8")))
                        usable = link.project.is_file() and not link.data.get("replaced")
                    except (OSError, ValueError, KeyError):
                        continue  # Leave an unreadable folder alone; it is someone's work.
                    if usable:
                        self._links[link.data["source"]] = link
            return dict(self._links)

    def find(self, source_id: str) -> Link | None:
        return self.links().get(source_id)

    def create(self, source: Source, build: Callable[[Path], Path]) -> Link:
        """Make a copy. ``build`` fills a private folder and returns the project in it."""
        self.root.mkdir(parents=True, exist_ok=True)
        staging = self.root / (STAGING_PREFIX + uuid.uuid4().hex)
        staging.mkdir()
        try:
            stat, digest = source.path.stat(), sha256(source.path)
            project = build(staging)
            data = {"schema": 1, "source": source.id, "path": str(source.path), "selector": source.selector,
                    "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": digest,
                    "project": project.name, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            self._write(staging, data)
            with self.lock:
                existing = self.find(source.id)
                if existing is not None:
                    return existing  # Another request made it first; keep that one.
                folder = self.root / uuid.uuid4().hex
                rename(staging, folder)
                link = Link(folder, data)
                self._links[source.id] = link
                return link
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def relink(self, link: Link, source: Source) -> Link:
        """Attach a copy to its song's present place and contents."""
        stat = source.path.stat()
        data = {**link.data, "source": source.id, "path": str(source.path), "selector": source.selector,
                "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": sha256(source.path)}
        return self._update(link, data)

    def retire(self, link: Link):
        """Stop using a copy for its song. The folder stays where it is."""
        self._update(link, {**link.data, "replaced": True})

    def _update(self, link: Link, data: dict) -> Link:
        with self.lock:
            self._write(link.folder, data)
            links = self.links()
            links.pop(link.data["source"], None)
            updated = Link(link.folder, data)
            if not data.get("replaced"):
                links[data["source"]] = updated
            self._links = links
            return updated

    @staticmethod
    def _write(folder: Path, data: dict):
        temporary = folder / (LINK + ".tmp")
        temporary.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, folder / LINK)
