"""Prepared songs: a chart and its decoded audio, cached by file content."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path

from .basstab import read_basstab, read_snapshot
from .chart import CHART_VERSION, ImportFailure, finish_chart
from .media import trim_cache
from .paths import STATE_ROOT
from .rocksmith import read_rocksmith
from .tonelib import read_tonelib

CACHE = STATE_ROOT / ".cache/songs"
EXPORTS = STATE_ROOT / ".cache/exports"
CACHE_BUDGET = 4 * 1024 ** 3
CACHE_VERSION = f"tab-player-chart-v{CHART_VERSION}\0".encode("ascii")
SONG_SUFFIXES = (".basstab", ".song", ".psarc")
UNSUPPORTED = "Choose a BassTab .basstab, ToneLib .song or Windows Rocksmith .psarc file."
IMPORT_LOCK = threading.Lock()


def chart_key(path: Path, arrangement: str | None) -> str:
    """Identifies one arrangement of one exact file, for this chart format."""
    digest = hashlib.sha256(CACHE_VERSION)
    if arrangement:
        digest.update(arrangement.encode("utf-8") + b"\0")
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cached_chart(folder: Path) -> dict | None:
    manifest = folder / "chart.json"
    if not manifest.exists():
        return None
    chart = json.loads(manifest.read_text(encoding="utf-8"))
    audio = folder / chart["audio_file"]
    if not audio.exists():
        return None  # Evicted by the cache budget; import it again.
    os.utime(audio, None)
    return chart


def read_song(path: Path, suffix: str, staging: Path, arrangement: str | None) -> dict:
    if suffix == ".basstab":
        return read_basstab(path, staging)
    if suffix == ".song":
        return read_tonelib(path, staging)
    if suffix == ".psarc":
        return read_rocksmith(path, staging, arrangement)
    raise ImportFailure(UNSUPPORTED)


def prepare(path: Path, original_name: str | None = None, *, arrangement: str | None = None) -> dict:
    """Import a song file into the cache, or return its existing chart."""
    name = original_name or path.name
    suffix = Path(name).suffix.lower()
    if suffix not in SONG_SUFFIXES:
        raise ImportFailure(UNSUPPORTED)
    key = chart_key(path, arrangement)
    CACHE.mkdir(parents=True, exist_ok=True)
    destination = CACHE / key
    with IMPORT_LOCK:
        chart = cached_chart(destination)
        if chart is not None:
            return chart
        with tempfile.TemporaryDirectory(prefix="preparing-", dir=CACHE) as working:
            staging = Path(working)
            chart = read_song(path, suffix, staging, arrangement)
            chart.update(id=key, filename=name, audio_url=f"/songs/{key}/{chart['audio_file']}")
            (staging / "chart.json").write_text(json.dumps(chart, ensure_ascii=False), encoding="utf-8")
            destination.mkdir(exist_ok=True)
            for item in staging.iterdir():
                item.replace(destination / item.name)
        trim_cache(CACHE, "*/audio.*", CACHE_BUDGET)
        return chart


def prepare_version(project: Path, snapshot: Path) -> dict:
    """The chart of a review version: other notes over the project's own recording.

    Its id covers the project and the notes, so no two versions share a chart.
    The audio stays with the project's chart and is not stored again.
    """
    base = prepare(project)
    digest = hashlib.sha256(CACHE_VERSION + b"version\0" + base["id"].encode("ascii") + b"\0" + snapshot.read_bytes())
    key = digest.hexdigest()
    folder = CACHE / key
    with IMPORT_LOCK:
        manifest = folder / "chart.json"
        if manifest.is_file():
            return json.loads(manifest.read_text(encoding="utf-8"))
        chart = finish_chart({**base, "notes": read_snapshot(snapshot, len(base["tuning"])), "id": key})
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=folder, suffix=".tmp", delete=False, encoding="utf-8") as file:
            json.dump(chart, file, ensure_ascii=False)
        os.replace(file.name, manifest)
    return chart
