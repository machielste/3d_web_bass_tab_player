"""Bounded, on-demand media work: preview clips, play jobs and cache budgets."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import wave
import zipfile
from collections import OrderedDict
from pathlib import Path

from .chart import CHART_VERSION, ImportFailure, audio_suffix
from .projects import Source
from .psarc import Psarc
from .rocksmith import NO_WINDOW, find_audio

PREVIEW_SECONDS = 30
PREVIEW_TIMEOUT = 45
PREVIEW_BUDGET = 256 * 1024 * 1024
SWEEP_INTERVAL = 30
RECENT_SECONDS = 600
LEFTOVER_SECONDS = 3600
MAX_JOBS = 128
MAX_CLIENTS = 64
CACHE_SWEEP_LOCK = threading.Lock()
CACHE_SWEEPS = {}


def trim_cache(folder: Path, pattern: str, budget: int):
    """Delete the least recently used matching files beyond a soft size budget."""
    with CACHE_SWEEP_LOCK:
        sweep_key = (str(folder), pattern)
        if time.monotonic() - CACHE_SWEEPS.get(sweep_key, -1000) < SWEEP_INTERVAL:
            return
        CACHE_SWEEPS[sweep_key] = time.monotonic()
        files = []
        for file in folder.glob(pattern):
            try:
                files.append((file, file.stat()))
            except OSError:
                pass
        files.sort(key=lambda item: item[1].st_mtime)
        total = sum(stat.st_size for _, stat in files)
        for file, stat in files:
            if total <= budget or time.time() - stat.st_mtime < RECENT_SECONDS:
                break  # Keep recently used/playing assets; the budget is soft.
            try:
                file.unlink()
                total -= stat.st_size
            except OSError:
                pass


def remove_leftovers(folder: Path, *patterns: str):
    """Delete work files and folders that a killed or crashed run left behind.
    Recent ones are kept: another player may share this state folder."""
    for pattern in patterns:
        for item in folder.glob(pattern):
            try:
                if time.time() - item.stat().st_mtime < LEFTOVER_SECONDS:
                    continue
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
            except OSError:
                pass


class ForwardReader:
    """Forward seeks for WAV chunk padding on an unseekable decoder pipe."""

    def __init__(self, source):
        self.source, self.position = source, 0

    def read(self, size=-1):
        data = self.source.read(size)
        self.position += len(data)
        return data

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        target = offset + self.position if whence == 1 else offset
        if whence not in (0, 1) or target < self.position:
            raise OSError("The preview pipe cannot seek backwards")
        while self.position < target:
            if not self.read(min(65536, target - self.position)):
                raise EOFError("The preview audio ended unexpectedly")
        return self.position


def make_preview(song: dict, media: Path, decoder: Path) -> dict:
    """A short WAV excerpt of a catalog song, cached by its media key."""
    output = media / (song["media_key"] + ".wav")
    if output.exists():
        os.utime(output, None)
        return dict(audio_url=f"/library/media/{output.name}")
    with tempfile.TemporaryDirectory(dir=media, prefix="preview-") as temp:
        temp = Path(temp)
        source, start = preview_source(song, temp)
        if not decoder.exists():
            raise ImportFailure("Launch with Start Player.cmd to install the preview decoder.")
        clip = temp / "clip.wav"
        decode_excerpt(decoder, source, clip, start)
        clip.replace(output)
    trim_cache(media, "*.wav", PREVIEW_BUDGET)
    return dict(audio_url=f"/library/media/{output.name}")


def preview_source(song: dict, temp: Path) -> tuple[Path, float]:
    """Extract the audio to decode, and where in it the excerpt starts."""
    metadata, path = song["metadata"], Path(song["path"])
    start = min(30, metadata["duration"] * .2)
    if path.suffix.lower() == ".psarc":
        archive = Psarc(path)
        audio = find_audio(archive, metadata["attrs"], preview=True)
        if audio:
            start = 0  # Rocksmith ships its own excerpt.
        else:
            audio = find_audio(archive, metadata["attrs"])
        if not audio:
            raise ImportFailure("No matching preview audio was found.")
        source = temp / "source.wem"
        holder, entry = audio
        source.write_bytes(holder.read(entry))
        return source, start
    with zipfile.ZipFile(path) as archive, archive.open(metadata["audio_entry"]) as backing:
        magic = backing.read(12)
        suffix = audio_suffix(magic)
        if not suffix:
            raise ImportFailure("The preview audio format is unsupported.")
        source = temp / ("source" + suffix)
        with source.open("wb") as target:
            target.write(magic)
            shutil.copyfileobj(backing, target)
    return source, start


def decode_excerpt(decoder: Path, source: Path, clip: Path, start: float):
    """Decode only the excerpt, rather than a full song-sized WAV. The decoder
    is killed once enough PCM has been read, even for long ToneLib tracks."""
    process = subprocess.Popen([str(decoder), "-i", "-p", str(source)], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    timer = threading.Timer(PREVIEW_TIMEOUT, process.kill)
    timer.start()
    try:
        with wave.open(ForwardReader(process.stdout), "rb") as incoming:
            rate, width, channels = incoming.getframerate(), incoming.getsampwidth(), incoming.getnchannels()
            skip = int(start * rate)
            while skip:
                data = incoming.readframes(min(skip, rate))
                if not data:
                    break
                skip -= len(data) // (width * channels)
            with wave.open(str(clip), "wb") as output:
                output.setparams((channels, width, rate, 0, "NONE", "not compressed"))
                for _ in range(PREVIEW_SECONDS):
                    data = incoming.readframes(rate)
                    if not data:
                        break
                    output.writeframesraw(data)
        if clip.stat().st_size <= 44:
            raise ImportFailure("The preview contains no audio.")
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        process.stdout.close()


def song_source(song: dict) -> Source:
    """What a catalog row stands for, with the names a personal copy should keep."""
    if song.get("source"):  # Played from its personal copy.
        return song["source"]
    metadata = song["metadata"]
    return Source(Path(song["path"]), metadata["selector"], {key: metadata.get(key) for key in ("title", "album", "year")})


class MediaJobs:
    """One decoder at a time. Play jumps queued previews; stale previews skip."""

    def __init__(self, library, prepare, chart_cache: Path, decoder: Path, on_play=None):
        self.library, self.prepare, self.chart_cache, self.decoder = library, prepare, chart_cache, decoder
        self.on_play = on_play  # Turns a chart and its Source into what the page gets.
        self.queue, self.lock = queue.PriorityQueue(), threading.Lock()
        self.jobs, self.latest, self.serial = OrderedDict(), OrderedDict(), 0
        threading.Thread(target=self._run, name="library-media", daemon=True).start()

    def submit(self, kind: str, song_id: str, client: str = "", selection: int = 0) -> dict:
        song = self.library.source(song_id)
        with self.lock:
            if kind == "preview":
                self.latest[client] = max(self.latest.get(client, -1), selection)
                self.latest.move_to_end(client)
                while len(self.latest) > MAX_CLIENTS:
                    self.latest.popitem(last=False)
            key = uuid.uuid4().hex
            self.serial += 1
            self.jobs[key] = dict(state="queued", kind=kind)
            self.queue.put((0 if kind == "play" else 1, self.serial, key, song, client, selection))
            for old in list(self.jobs):
                if len(self.jobs) <= MAX_JOBS:
                    break
                if self.jobs[old]["state"] in ("ready", "error", "cancelled") and old != key:
                    del self.jobs[old]
        return dict(job=key)

    def cancel_preview(self, client: str, selection: int):
        """Skip this client's queued previews older than the given selection."""
        with self.lock:
            self.latest[client] = max(self.latest.get(client, -1), selection)

    def get(self, key: str) -> dict:
        with self.lock:
            return dict(self.jobs.get(key, dict(state="error", error="This request expired. Try again.")))

    def _run(self):
        while True:
            _, _, key, song, client, selection = self.queue.get()
            with self.lock:
                job = self.jobs[key]
                if job["kind"] == "preview" and self.latest.get(client) != selection:
                    job["state"] = "cancelled"
                    continue
                job["state"] = "working"
            self.library.interactive.set()  # The folder scan yields to the listener.
            try:
                if job["kind"] == "preview":
                    result = make_preview(song, self.library.media, self.decoder)
                else:
                    result = self._play(song)
                with self.lock:
                    job.update(state="ready", result=result)
            except Exception as error:
                with self.lock:
                    job.update(state="error", error=str(error) or "This song could not be opened.")
            finally:
                self.library.interactive.clear()

    def _play(self, song: dict) -> dict:
        chart = self._prepared_chart(song)
        if chart is None:
            chart = self.prepare(Path(song["path"]), arrangement=song["metadata"]["selector"] or None)
            self.library.prepared(song, chart["id"])
        if self.on_play:
            return self.on_play(chart, song_source(song))
        return chart

    def _prepared_chart(self, song: dict) -> dict | None:
        """The chart from an earlier play, without rehashing the source file."""
        if not song["prepared"]:
            return None
        manifest = self.chart_cache / song["prepared"] / "chart.json"
        if not manifest.is_file():
            return None
        chart = json.loads(manifest.read_text(encoding="utf-8"))
        audio = manifest.parent / chart["audio_file"]
        if chart.get("chart_version") != CHART_VERSION or not audio.is_file():
            return None
        os.utime(audio, None)
        return chart
