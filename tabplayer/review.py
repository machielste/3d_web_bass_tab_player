"""Comment-driven review of songs, using the bass transcriber's engine.

The player never edits a song itself. Comments, AI passes and new versions are
handled by ``python -m bass_transcriber.review`` from the transcriber project
(a sibling folder by default, or ``TAB_PLAYER_TRANSCRIBER``), run in that
project's own environment. The original file is never changed:

- a ``.basstab`` project keeps its versions in a ``.review`` folder beside it;
- for any other song, the first edit makes a personal native copy
  (:mod:`tabplayer.projects`), and its versions live there. A generated
  ToneLib song that was already reviewed takes its history along.

An AI Overhaul goes over a whole song without comments. It runs as the same kind
of background pass, so a song has at most one, and other songs stay playable.
GPT-6.3 Astra (through the Codex CLI) hears the recording; Claude reads the score
and numbers measured from it.

A new song starts from a recording: the engine transcribes it into a new folder of
the transcriber's outputs, which is version 1, and can then let an agent make
version 2. One transcription runs at a time, because it uses the graphics card.

The browser refers to a song by its source id, which is its library id, and to a
version by number. The server only resolves songs it opened itself or that the
library lists, so a page can never point the engine at an arbitrary path.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from . import charts
from .chart import CHART_VERSION, ImportFailure
from .paths import RESOURCE_ROOT
from .projects import Link, Projects, Source, safe_name, sha256
from .rocksmith import NO_WINDOW

ENGINE_ENV = "TAB_PLAYER_TRANSCRIBER"
RECORDINGS = (".mp3", ".flac", ".wav", ".ogg", ".m4a")
VIDEOS = (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi")
VIDEO_LINK = re.compile(r"https?://\S+")  # Downloaded by the transcriber, for example from YouTube.
STYLES = ("combined", "balanced", "avoid_open")
TUNINGS = ("EADG", "DADG", "BEADG")  # Open strings, low to high; DADG is four-string drop D.
AGENTS = ("astra", "claude")
SESSION_SUFFIX = ".review"
COMMAND_TIMEOUT = 120
HEARTBEAT_STALE_SECONDS = 90
MAX_MESSAGES = 6
NOT_FROM_LIBRARY = "Open this song from the library to review it."
KINDS = {".psarc": "rocksmith", ".song": "tonelib", ".basstab": "basstab"}
# What the importers do not read, recorded in each copy they make.
LIMITS = {".psarc": ["Every sustained string of a chord has the chord's longest sustain",
                     "Bends are marked without their curve",
                     "Vibrato, tapping, hammer-ons and pull-offs are not read"]}


def engine_root() -> Path | None:
    """The transcriber project, when it is installed beside the player or configured."""
    configured = os.environ.get(ENGINE_ENV)
    root = Path(configured) if configured else RESOURCE_ROOT.parent / "transcriber_v3"
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if python.is_file() and (root / "src/bass_transcriber/review/__main__.py").is_file():
        return root
    return None


def find_engine() -> list[str] | None:
    """The command that runs the review engine, or None when it is not installed."""
    root = engine_root()
    if root is None:
        return None
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return [str(python), "-m", "bass_transcriber.review"]


def find_outputs() -> Path | None:
    """Where new transcriptions go: the transcriber's own outputs folder."""
    root = engine_root()
    return root / "outputs" if root is not None else None


def kill_tree(process: subprocess.Popen) -> None:
    """Stop a process and everything it started, such as the models or Codex."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True,
                       creationflags=NO_WINDOW, check=False)
    if process.poll() is None:
        process.kill()


def session_dir(song: Path) -> Path:
    """Where the engine keeps a song's versions and comments."""
    if song.suffix.lower() == ".basstab":
        return song.with_name(song.name + SESSION_SUFFIX)
    if song.parent.name.endswith(SESSION_SUFFIX) and (song.parent / "session.json").is_file():
        return song.parent
    return song.with_name(song.stem + SESSION_SUFFIX)


def has_session(song: Path) -> bool:
    return (session_dir(song) / "session.json").is_file()


def can_write(folder: Path) -> bool:
    """Whether versions can be stored here; permissions alone do not tell on Windows."""
    try:
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


class Review:
    """Songs by source id, engine calls and background AI passes."""

    def __init__(self, prepare: Callable, engine: list[str] | None = None, *, prepare_version: Callable | None = None,
                 projects: Projects | None = None, locate: Callable[[str], Source | None] = lambda source_id: None,
                 outputs: Path | None = None, on_new_song: Callable[[], None] = lambda: None):
        self.prepare, self.prepare_version = prepare, prepare_version
        self.engine = engine
        self.outputs = outputs  # Where new transcriptions go; None when there is no transcriber.
        self.on_new_song = on_new_song  # Lets the library pick up a new project.
        self.processes: dict[str, subprocess.Popen] = {}  # Running engine commands by job id.
        self.projects = projects or Projects(Path(tempfile.gettempdir()) / "tab-player-no-projects")
        self.locate = locate  # Finds a library song that was not opened since the server started.
        self.sources: dict[str, Source] = {}
        self.jobs: dict[str, dict] = {}  # By project path.
        self.lock = threading.Lock()
        self.copying: dict[str, threading.Lock] = {}

    # Which song a request is about

    def register(self, source: Source) -> str:
        with self.lock:
            self.sources[source.id] = source
        return source.id

    def opened(self, chart: dict, source: Source, version: int = 1) -> dict:
        """A chart as the page gets it. The cached chart itself stays free of
        session details, because two files with the same contents share it."""
        return {**chart, "source": self.register(source), "version": version}

    def source(self, source_id: str) -> Source:
        with self.lock:
            source = self.sources.get(source_id)
        if source is None and source_id:
            source = self.locate(source_id)
            if source is not None:
                self.register(source)
        if source is None:
            raise ImportFailure(NOT_FROM_LIBRARY)
        return source

    def project_of(self, source: Source) -> Path | None:
        """The file that holds this song's versions, or None while it was never edited."""
        link = self.projects.find(source.id)
        if link is not None:
            return link.project
        if not source.path.is_file():
            raise ImportFailure("This song's file is no longer available.")
        suffix = source.path.suffix.lower()
        if suffix == ".basstab" and (has_session(source.path) or can_write(source.path.parent)):
            return source.path
        return source.path if suffix == ".song" and has_session(source.path) else None

    def editable(self, source: Source) -> Path:
        """Like :meth:`project_of`, but makes the personal copy when there is none."""
        with self.lock:
            lock = self.copying.setdefault(source.id, threading.Lock())
        with lock:  # Two quick comments must not make two copies.
            project = self.project_of(source)
            if project is not None and project.suffix.lower() == ".basstab":
                return project
            if project is not None:
                try:
                    return self._migrate(source).project
                except ImportFailure as failure:
                    # The old review still works; keep using it rather than lose anything.
                    print(f"Kept the ToneLib review of {source.path.name}: {failure}", flush=True)
                    return project
            return self._copy(source).project

    def _copy(self, source: Source) -> Link:
        def build(folder: Path) -> Path:
            if source.path.suffix.lower() == ".basstab":  # From a read-only place.
                return Path(shutil.copyfile(source.path, folder / source.path.name))
            chart = self.prepare(source.path, arrangement=source.selector or None)
            output = folder / (safe_name(chart["title"].removesuffix(" - Bass")) + ".basstab")
            suffix = source.path.suffix.lower()
            origin = {"kind": KINDS[suffix], "file": source.path.name, "sha256": sha256(source.path),
                      "importer": f"tab-player chart v{CHART_VERSION}"}
            if source.selector:
                origin["selector"] = source.selector
            if suffix in LIMITS:
                origin["limits"] = LIMITS[suffix]
            request = folder / "request.json"
            request.write_text(json.dumps({"chart": chart, "source": origin, "album": source.details.get("album"),
                                           "year": source.details.get("year")}), encoding="utf-8")
            arguments = ["--run-of", str(source.path)] if suffix == ".song" else []
            self.run("import", str(request), "--audio", str(self.audio_of(chart)), "--output", str(output), *arguments)
            request.unlink()
            return output

        return self.projects.create(source, build)

    def _migrate(self, source: Source) -> Link:
        def build(folder: Path) -> Path:
            output = folder / (safe_name(source.path.stem.removesuffix(".bass")) + ".basstab")
            self.run("migrate", str(source.path), "--output", str(output))
            return output

        return self.projects.create(source, build)

    @staticmethod
    def audio_of(chart: dict) -> Path:
        return charts.CACHE / chart["id"] / chart["audio_file"]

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

    def status(self, source_id: str, version: int = 1) -> dict:
        """What the page shows: versions, comments and any AI pass in progress.
        Asking never creates anything."""
        if self.engine is None:
            return {"available": False, "reason": "Install the bass transcriber beside the player to review songs."}
        try:
            source = self.source(source_id)
            project = self.project_of(source)
        except ImportFailure as error:
            return {"available": False, "reason": str(error)}
        session = self.run("status", str(project))["status"] if project is not None and has_session(project) else None
        return self._describe(source, project, session, version)

    def job(self, source_id: str) -> dict:
        project = self.project_of(self.source(source_id))
        return self._job(project) if project is not None else {"state": "idle"}

    def add_comment(self, source_id: str, version: int, seconds: float, text: str) -> dict:
        source = self.source(source_id)
        project = self.editable(source)
        result = self.run("comment", "add", str(project), "--version", str(version),
                          "--time", f"{seconds:.3f}", f"--text={text}")  # Text may start with "-".
        return {**self._describe(source, project, result["status"], version), "comment": result["comment"]}

    def delete_comment(self, source_id: str, comment_id: str, version: int = 1) -> dict:
        source = self.source(source_id)
        project = self.project_of(source)
        if project is None:
            raise ImportFailure("This comment no longer exists.")
        result = self.run("comment", "delete", str(project), comment_id)
        return self._describe(source, project, result["status"], version)

    def guidance(self, mode: str = "review") -> dict:
        """The standing instructions for one kind of AI pass, and the built-in default."""
        result = self.run("guidance", "--mode", _mode(mode), "show")
        return {key: result[key] for key in ("guidance", "is_default", "default")}

    def set_guidance(self, text: str, mode: str = "review") -> dict:
        change = ("set", f"--text={text}") if text.strip() else ("reset",)
        result = self.run("guidance", "--mode", _mode(mode), *change)
        return {key: result[key] for key in ("guidance", "is_default", "default")}

    def revise(self, source_id: str, version: int) -> dict:
        """Start an AI pass in the background; the page polls :meth:`job`."""
        if self.engine is None:
            raise ImportFailure("The bass transcriber was not found next to the player.")
        source = self.source(source_id)
        project = self.project_of(source)
        if project is None:
            raise ImportFailure("Add a comment first.")
        return self._start(project, version, "revise", str(project), "--version", str(version), source=source)

    def cancel(self, source_id: str) -> dict:
        """Stop the running pass. It saves nothing and the song stays as it is."""
        project = self.project_of(self.source(source_id))
        if project is not None and has_session(project):
            self.run("cancel", str(project))
        return self.job(source_id)

    # AI Overhaul

    def overhaul_plan(self, source_id: str) -> dict:
        """Everything to show before an overhaul starts. Creates nothing."""
        state = self.status(source_id)
        if not state["available"]:
            return state
        source = self.source(source_id)
        project = self.project_of(source)
        session = state["session"] or {}
        versions = session.get("versions") or [{"number": 1, "summary": ""}]
        past = [v for v in versions if v.get("mode") == "overhaul" and v.get("usage", {}).get("duration_ms")]
        given = self.run("overhaul", "inputs", str(project or source.path))
        return {**state, "title": source.title, "inputs": given["inputs"], "agents": _agents(given),
                "versions": versions,
                "last_minutes": round(past[-1]["usage"]["duration_ms"] / 60000, 1) if past else None,
                "prepared": self._prepared(project)}

    def overhaul(self, source_id: str, version: int, request: str, agent: str = "astra", video: str = "") -> dict:
        """Start a whole-song pass in the background. ``video`` is a cover for Astra to look at."""
        if self.engine is None:
            raise ImportFailure("The bass transcriber was not found next to the player.")
        if agent not in AGENTS:
            raise ImportFailure("Choose Astra or Claude for the overhaul.")
        cover = _cover(video, agent)
        source = self.source(source_id)
        project = self._native(source)
        return self._start(project, version, "overhaul", "run", str(project), "--version", str(version),
                           f"--request={request}", f"--agent={agent}", *cover, source=source)

    def prepare_overhaul(self, source_id: str, version: int, request: str, video: str) -> dict:
        """Write a folder with the score, the recording and a prompt for an agent in another app."""
        project = self._native(self.source(source_id))
        result = self.run("overhaul", "prepare", str(project), "--version", str(version), f"--request={request}",
                          *_cover(video))
        return {"folder": result["folder"], "name": Path(result["folder"]).name}

    def publish_overhaul(self, source_id: str, name: str) -> dict:
        """Read an edited folder back. It is named, so a page cannot point at another place."""
        project = self.project_of(self.source(source_id))
        if project is None or name not in [folder["name"] for folder in self._prepared(project)]:
            raise ImportFailure("This prepared folder no longer exists.")
        return self.run("overhaul", "publish", str(session_dir(project) / "trials" / name))["result"]

    def running(self) -> list[dict]:
        """Passes and transcriptions since the player started, for the library view; newest first."""
        with self.lock:
            jobs = [_public(job) for job in self.jobs.values()]
        return sorted(jobs, key=lambda job: job["started"], reverse=True)

    # New songs from recordings

    def transcription_plan(self) -> dict:
        """What the New song dialog offers. Asking creates nothing."""
        if self.engine is None or self.outputs is None:
            return {"available": False, "reason": "Install the bass transcriber beside the player to transcribe songs."}
        with self.lock:
            busy = next((_public(job) for job in self.jobs.values()
                         if job["mode"] == "transcribe" and job["state"] == "running"), None)
        return {"available": True, "folder": str(self.outputs), "job": busy,
                "agents": _agents(self.run("overhaul", "inputs"))}

    def transcribe(self, path: str, tuning: str, style: str, agent: str, request: str = "", video: str = "") -> dict:
        """Turn a recording into a new song in the background, then let ``agent`` improve it.

        ``agent`` may be empty for version 1 alone; ``request`` and, for Astra, ``video`` steer
        its pass, as in an AI Overhaul. The page follows the job in :meth:`running`.
        """
        if self.engine is None or self.outputs is None:
            raise ImportFailure("The bass transcriber was not found next to the player.")
        recording = Path(path.strip().strip('"'))
        if not recording.is_absolute() or not recording.is_file():
            raise ImportFailure("Choose a recording on this computer.")
        if recording.suffix.lower() not in RECORDINGS:
            raise ImportFailure("Choose an MP3, FLAC, WAV, Ogg or M4A recording.")
        if tuning not in TUNINGS or style not in STYLES or agent not in ("", *AGENTS):
            raise ImportFailure("Choose a bass tuning, a fingering style and an agent.")
        request = request.strip()
        if request and not agent:
            raise ImportFailure("A request is for the AI pass. Choose Astra or Claude to follow it.")
        cover = _cover(video, agent or "none")
        command = ["transcribe", str(recording), "--output-root", str(self.outputs), "--tuning", tuning,
                   "--fingering-profile", style, *(["--overhaul", agent] if agent else []),
                   *([f"--request={request}"] if request else []), *cover]
        with self.lock:
            if any(job["mode"] == "transcribe" and job["state"] == "running" for job in self.jobs.values()):
                raise ImportFailure("A song is already being transcribed. Wait for it to finish first.")
            job = {"id": uuid.uuid4().hex, "state": "running", "messages": ["Starting"], "started": time.time(),
                   "mode": "transcribe", "source": None, "title": recording.stem, "agent": agent}
            self.jobs[f"transcribe:{job['id']}"] = job
        threading.Thread(target=self._work, args=(job, [*self.engine, *command]), name="transcription",
                         daemon=True).start()
        return _public(job)

    def cancel_transcription(self, job_id: str) -> dict:
        """Stop a transcription. Once version 1 exists only the AI pass stops, and the song stays."""
        with self.lock:
            job = self.jobs.get(f"transcribe:{job_id}")
            process = self.processes.get(job_id)
            if job is None or job["state"] != "running":
                raise ImportFailure("This transcription is no longer running.")
            job["cancelling"] = True
            project = Path(job["project"]) if job.get("project") else None
            passing = project is not None and self._job(project)["state"] == "running"
        if passing:
            self.run("cancel", str(project))  # The pass stops itself and saves nothing.
        elif process is not None:
            kill_tree(process)
        with self.lock:
            return _public(job)

    def _found_project(self, job: dict, project: Path):
        """The new song exists: the page can open it, and the library should list it."""
        source = Source(project, "", {"title": job["title"]})
        self.register(source)
        with self.lock:
            job.update(project=str(project), source=source.id)
        self.on_new_song()

    def _native(self, source: Source) -> Path:
        project = self.editable(source)
        if project.suffix.lower() != ".basstab":
            raise ImportFailure("This song's old review could not be converted, so it cannot be overhauled.")
        return project

    @staticmethod
    def _prepared(project: Path | None) -> list[dict]:
        if project is None:
            return []
        folders = sorted(session_dir(project).glob("trials/overhaul-*/trial.json"), reverse=True)
        return [{"name": file.parent.name, "folder": str(file.parent)} for file in folders[:5]]

    def open_version(self, source_id: str, number: int) -> dict:
        """Prepare one version of a song for playback."""
        source = self.source(source_id)
        project = self.project_of(source)
        if project is None or (number == 1 and project == source.path):
            if number != 1:
                raise ImportFailure("This song has no review versions yet.")
            return self.opened(self.prepare(source.path, arrangement=source.selector or None), source)
        if number == 1:
            return self.opened(self.prepare(project), source)
        session = self.run("status", str(project))["status"]
        if session is None:
            raise ImportFailure("This song has no review versions yet.")
        version = next((v for v in session["versions"] if v["number"] == number), None)
        if version is None:
            raise ImportFailure(f"Version {number} does not exist.")
        if version.get("snapshot"):
            chart = self.prepare_version(project, Path(version["snapshot"]))
        else:  # A ToneLib review: every version is a song of its own.
            chart = self.prepare(Path(version["song"]))
        return self.opened(chart, source, number)

    def export(self, source_id: str, number: int, folder: Path) -> Path:
        """Write a version as a project of its own into ``folder``."""
        source = self.source(source_id)
        project = self.project_of(source) or source.path
        if project.suffix.lower() != ".basstab":
            raise ImportFailure("Comment on this song first. Its versions can be saved from then on.")
        name = project.stem + (f" v{number}" if number > 1 else "")
        output = folder / f"{name}.basstab"
        self.run("export", str(project), "--version", str(number), "--output", str(output))
        return output

    def resolve_change(self, source_id: str, choice: str) -> dict:
        """After the original file changed: keep the personal copy, or start from the new file."""
        source = self.source(source_id)
        link = self.projects.find(source.id)
        if link is None or not source.path.is_file():
            raise ImportFailure("There is no changed original to choose.")
        if self._job(link.project)["state"] == "running":
            raise ImportFailure("Wait for the AI pass to finish first.")
        if choice == "keep":
            self.projects.relink(link, source)
        elif choice == "replace":
            self.projects.retire(link)
        else:
            raise ImportFailure("Choose your copy or the changed file.")
        return {"ok": True, "kept_in": str(link.folder)}

    # Background passes

    def _start(self, project: Path, version: int, *command: str, source: Source) -> dict:
        key = str(project)
        with self.lock:
            if self._job(project)["state"] == "running":
                raise ImportFailure("An AI pass is already running for this song.")
            job = {"id": uuid.uuid4().hex, "state": "running", "messages": ["Starting"], "started": time.time(),
                   "version": version, "mode": command[0], "source": source.id, "title": source.title}
            self.jobs[key] = job
        threading.Thread(target=self._work, args=(job, [*self.engine, *command]), name="review-pass", daemon=True).start()
        return dict(job)

    def _work(self, job: dict, command: list[str]):
        try:
            final = None
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  encoding="utf-8", errors="replace", creationflags=NO_WINDOW) as process:
                with self.lock:
                    self.processes[job["id"]] = process
                # Read stderr alongside, so that the models' logging can never fill its pipe.
                errors: list[str] = []
                reader = threading.Thread(target=lambda: errors.extend(process.stderr), daemon=True)
                reader.start()
                for line in process.stdout:
                    event = _parse(line)
                    if event is None:
                        continue
                    if event.get("event") == "progress":
                        with self.lock:
                            job["messages"] = (job["messages"] + [str(event.get("message", ""))])[-MAX_MESSAGES:]
                    elif event.get("event") == "project":
                        self._found_project(job, Path(str(event.get("path", ""))))
                    else:
                        final = event
                reader.join(timeout=5)
                stderr = "".join(errors)
            with self.lock:
                if final and final.get("ok"):
                    job.update(state="done", result=_outcome(job, final), finished=time.time())
                else:
                    error = (final or {}).get("error") or (stderr.strip().splitlines() or ["The AI pass failed."])[-1]
                    cancelled = error.startswith("Cancelled") or job.get("cancelling")
                    job.update(state="cancelled" if cancelled else "failed",
                               error="Cancelled." if cancelled and not error.startswith("Cancelled") else error,
                               finished=time.time())
        except Exception as error:  # Keep the page informed rather than hanging.
            with self.lock:
                job.update(state="failed", error=str(error) or "The AI pass could not start.", finished=time.time())
        finally:
            with self.lock:
                self.processes.pop(job["id"], None)
            if job["mode"] == "transcribe":
                self.on_new_song()

    def _job(self, project: Path) -> dict:
        """The pass of a song: ours, or one that outlived an earlier player."""
        ours = self.jobs.get(str(project))
        if ours is not None and ours["state"] == "running":
            return dict(ours)
        try:
            theirs = json.loads((session_dir(project) / "job.json").read_text(encoding="utf-8"))
            if theirs["state"] == "running" and time.time() - theirs["heartbeat"] < HEARTBEAT_STALE_SECONDS:
                return {"id": theirs["id"], "state": "running", "messages": [theirs.get("message", "Working")],
                        "version": theirs.get("base_version", 1), "mode": theirs.get("mode", "revise")}
        except (OSError, ValueError, KeyError):
            pass
        return dict(ours) if ours is not None else {"state": "idle"}

    # Helpers

    def _describe(self, source: Source, project: Path | None, session: dict | None, version: int) -> dict:
        numbers = [v["number"] for v in session["versions"]] if session else [1]
        link = self.projects.find(source.id)
        changed = link is not None and source.path != link.project and source.path.is_file() \
            and not link.matches_file(source.path)
        with self.lock:
            job = self._job(project) if project is not None else {"state": "idle"}
        return {
            "available": True, "current": version if version in numbers else 1, "session": session, "job": job,
            "personal": link is not None, "source_changed": changed,
            # What the first edit will do, so that the page can say so beforehand.
            "copies_on_edit": project is None or (link is None and project.suffix.lower() == ".song"),
        }


def _cover(video: str, agent: str = "") -> list[str]:
    """The command line's arguments for a cover video, a file or a link, which may be left out.

    Only Astra can watch one; ``agent`` is empty for a folder that goes to another app.
    """
    video = video.strip().strip('"')
    if not video:
        return []
    if agent and agent != "astra":
        raise ImportFailure("Only Astra can watch a video. Choose Astra, or leave the video out.")
    if VIDEO_LINK.fullmatch(video):
        return ["--video", video]
    path = Path(video)
    if not path.is_absolute() or not path.is_file():
        raise ImportFailure("Choose a cover video on this computer, or paste a link to one.")
    if path.suffix.lower() not in VIDEOS:
        raise ImportFailure("Choose an MP4, MKV, WebM, MOV, M4V or AVI video.")
    return ["--video", str(path)]


def _public(job: dict) -> dict:
    """What the page sees of a job."""
    return {key: job[key] for key in ("id", "source", "title", "mode", "state", "messages", "result", "error",
                                      "started", "agent") if key in job}


def _outcome(job: dict, final: dict) -> dict | None:
    """A finished job's result. A transcription's also names its song and its AI pass."""
    if job["mode"] != "transcribe":
        return final.get("result")
    return {"project": final.get("project"), "notes": final.get("notes"), "bpm": final.get("bpm"),
            "overhaul": final.get("result"), "overhaul_error": final.get("overhaul_error")}


def _agents(given: dict) -> list[dict]:
    """The agents an engine offers; an older engine only runs Claude."""
    if given.get("agents"):
        return given["agents"]
    return [{"id": "claude", "name": "Claude", "available": True, "hears": False, "usage": "Claude Code",
             "inputs": given.get("inputs", [])}]


def _mode(mode: str) -> str:
    if mode not in ("review", "overhaul"):
        raise ImportFailure("Unknown kind of instructions.")
    return mode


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
