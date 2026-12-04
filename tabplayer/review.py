"""Comment-driven review of generated songs, using the bass transcriber's engine.

The player never edits a song itself. Comments, AI passes and new versions are
handled by ``python -m bass_transcriber.review`` from the transcriber project
(a sibling folder by default, or ``TAB_PLAYER_TRANSCRIBER``), run in that
project's own environment. Versions are written to a ``<song>.review`` folder
beside the original; the original file is never changed.

The browser only refers to songs by chart id. The server maps ids to files it
opened itself, so a page can never point the engine at an arbitrary path.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

from .chart import ImportFailure
from .paths import RESOURCE_ROOT
from .rocksmith import NO_WINDOW

ENGINE_ENV = "TAB_PLAYER_TRANSCRIBER"
SESSION_SUFFIX = ".review"
COMMAND_TIMEOUT = 120
MAX_MESSAGES = 6


def find_engine() -> list[str] | None:
    """The command that runs the review engine, or None when it is not installed."""
    configured = os.environ.get(ENGINE_ENV)
    root = Path(configured) if configured else RESOURCE_ROOT.parent / "transcriber_v3"
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if python.is_file() and (root / "src/bass_transcriber/review/__main__.py").is_file():
        return [str(python), "-m", "bass_transcriber.review"]
    return None


def session_dir(song: Path) -> Path:
    if song.parent.name.endswith(SESSION_SUFFIX) and (song.parent / "session.json").is_file():
        return song.parent
    return song.with_name(song.stem + SESSION_SUFFIX)


def same_file(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


class Review:
    """Song paths by chart id, engine calls and background AI passes."""

    def __init__(self, prepare, engine: list[str] | None = None):
        self.prepare = prepare
        self.engine = engine
        self.paths: dict[str, Path] = {}
        self.jobs: dict[str, dict] = {}  # By session folder.
        self.lock = threading.Lock()

    # Which file a chart came from

    def register(self, chart_id: str, path: Path):
        with self.lock:
            self.paths[chart_id] = Path(path).resolve()

    def path_for(self, chart_id: str) -> Path:
        with self.lock:
            path = self.paths.get(chart_id)
        if path is None:
            raise ImportFailure("Open this song from the library to review it.")
        if not path.is_file():
            raise ImportFailure("This song's file is no longer available.")
        return path

    # Engine calls

    def run(self, *arguments: str) -> dict:
        if self.engine is None:
            raise ImportFailure("The bass transcriber was not found next to the player.")
        try:
            completed = subprocess.run(
                [*self.engine, *arguments], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=COMMAND_TIMEOUT, creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise ImportFailure("The review engine did not answer in time.") from None
        result = _last_json(completed.stdout)
        if result is None:
            detail = completed.stderr.strip().splitlines()[-1:] or ["no output"]
            raise ImportFailure(f"The review engine failed: {detail[0]}")
        if not result.get("ok"):
            raise ImportFailure(result.get("error") or "The review request failed.")
        return result

    # Requests from the page

    def status(self, chart_id: str) -> dict:
        """What the page shows: versions, comments and any AI pass in progress."""
        if self.engine is None:
            return {"available": False, "reason": "Install the bass transcriber beside the player to review songs."}
        try:
            path = self.path_for(chart_id)
        except ImportFailure as error:
            return {"available": False, "reason": str(error)}
        if path.suffix.lower() != ".song":
            return {"available": False, "reason": "Only generated ToneLib songs can be reviewed."}
        folder = session_dir(path)
        session = None
        if (folder / "session.json").is_file():
            session = self.run("status", str(path))["status"]
        return self._describe(path, folder, session)

    def job(self, chart_id: str) -> dict:
        folder = session_dir(self.path_for(chart_id))
        with self.lock:
            return dict(self.jobs.get(str(folder)) or {"state": "idle"})

    def add_comment(self, chart_id: str, version: int, seconds: float, text: str) -> dict:
        path = self.path_for(chart_id)
        result = self.run("comment", "add", str(path), "--version", str(version),
                          "--time", f"{seconds:.3f}", f"--text={text}")  # Text may start with "-".
        return {**self._describe(path, session_dir(path), result["status"]), "comment": result["comment"]}

    def delete_comment(self, chart_id: str, comment_id: str) -> dict:
        path = self.path_for(chart_id)
        result = self.run("comment", "delete", str(path), comment_id)
        return self._describe(path, session_dir(path), result["status"])

    def guidance(self) -> dict:
        """The standing instructions sent with every AI pass, and the built-in default."""
        result = self.run("guidance", "show")
        return {key: result[key] for key in ("guidance", "is_default", "default")}

    def set_guidance(self, text: str) -> dict:
        result = self.run("guidance", "set", f"--text={text}") if text.strip() else self.run("guidance", "reset")
        return {key: result[key] for key in ("guidance", "is_default", "default")}

    def revise(self, chart_id: str, version: int) -> dict:
        """Start an AI pass in the background; the page polls :meth:`job`."""
        if self.engine is None:
            raise ImportFailure("The bass transcriber was not found next to the player.")
        path = self.path_for(chart_id)
        key = str(session_dir(path))
        with self.lock:
            if self.jobs.get(key, {}).get("state") == "running":
                raise ImportFailure("An AI pass is already running for this song.")
            job = {"state": "running", "messages": ["Starting"], "started": time.time(), "version": version}
            self.jobs[key] = job
        threading.Thread(target=self._revise, args=(job, path, version), name="review-pass", daemon=True).start()
        return dict(job)

    def open_version(self, chart_id: str, number: int) -> dict:
        """Prepare one version of the song currently open, for playback."""
        path = self.path_for(chart_id)
        session = self.run("status", str(path))["status"]
        if session is None:
            raise ImportFailure("This song has no review versions yet.")
        version = next((v for v in session["versions"] if v["number"] == number), None)
        if version is None:
            raise ImportFailure(f"Version {number} does not exist.")
        song = Path(version["song"])
        chart = self.prepare(song)
        self.register(chart["id"], song)
        return chart

    # Helpers

    def _revise(self, job: dict, path: Path, version: int):
        command = [*self.engine, "revise", str(path), "--version", str(version)]
        try:
            final = None
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  encoding="utf-8", errors="replace", creationflags=NO_WINDOW) as process:
                for line in process.stdout:
                    event = _parse(line)
                    if event is None:
                        continue
                    if event.get("event") == "progress":
                        with self.lock:
                            job["messages"] = (job["messages"] + [str(event.get("message", ""))])[-MAX_MESSAGES:]
                    else:
                        final = event
                stderr = process.stderr.read()
            with self.lock:
                if final and final.get("ok"):
                    job.update(state="done", result=final.get("result"), finished=time.time())
                else:
                    error = (final or {}).get("error") or (stderr.strip().splitlines() or ["The AI pass failed."])[-1]
                    job.update(state="failed", error=error, finished=time.time())
        except Exception as error:  # Keep the page informed rather than hanging.
            with self.lock:
                job.update(state="failed", error=str(error) or "The AI pass could not start.", finished=time.time())

    def _describe(self, path: Path, folder: Path, session: dict | None) -> dict:
        current = 1
        if session:
            current = next((v["number"] for v in session["versions"] if same_file(v["song"], path)), 1)
        with self.lock:
            job = dict(self.jobs.get(str(folder)) or {"state": "idle"})
        return {"available": True, "current": current, "session": session, "job": job}


def _parse(line: str) -> dict | None:
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _last_json(output: str) -> dict | None:
    for line in reversed(output.splitlines()):
        value = _parse(line)
        if value is not None:
            return value
    return None
