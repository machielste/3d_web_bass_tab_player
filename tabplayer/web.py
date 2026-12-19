"""The loopback HTTP API and file server behind the browser UI."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import subprocess
import tempfile
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from . import charts
from .chart import ImportFailure
from .paths import RESOURCE_ROOT, STATE_ROOT
from .rocksmith import NO_WINDOW

VERSION = "0.1.0"
MAX_UPLOAD = 1024 * 1024 * 1024
MAX_FAVORITES_UPLOAD = 16 * 1024 * 1024
MAX_JSON_BODY = 8192
MAX_REVIEW_BODY = 32 * 1024
REVIEW_PAGES = ("/api/review/status", "/api/review/job", "/api/review/jobs", "/api/review/guidance", "/api/review/overhaul",
                "/api/review/transcribe")
PICKER_TIMEOUT = 180
CONTENT_TYPES = {".js": "text/javascript", ".flac": "audio/flac", ".wav": "audio/wav"}
THREE = RESOURCE_ROOT / "node_modules/three"
STATIC = {"/" + file.name: file for file in (RESOURCE_ROOT / "static").iterdir() if file.is_file()}
STATIC["/"] = RESOURCE_ROOT / "static/index.html"
STATIC.update({"/vendor/" + name: THREE / "build" / name for name in ("three.module.js", "three.core.js")})
STATIC.update({"/vendor/lines/" + name: THREE / "examples/jsm/lines" / name
               for name in ("LineSegments2.js", "LineSegmentsGeometry.js", "LineMaterial.js")})
ART_PATH = re.compile(r"/library/art/([a-f0-9]{64})/([a-f0-9]{64})\.jpg")
MEDIA_PATH = re.compile(r"/library/media/([a-f0-9]{64}\.wav)")
SONG_PATH = re.compile(r"/songs/([a-f0-9]{64})/(chart\.json|audio\.(?:wav|flac|ogg))")
# Keeps the list usable for missing or unsupported artwork.
ART_PLACEHOLDER = (b'<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"><rect width="256" height="256" fill="#182c36"/>'
                   b'<path d="M64 96h128M64 128h128M64 160h128" stroke="#527e84" stroke-width="4"/></svg>')


def byte_range(value: str | None, size: int) -> tuple[int, int, bool]:
    """The first and last byte to send for a Range header, and whether it is partial."""
    if value is None:
        return 0, size - 1, False
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value)
    if not match or not size:
        raise ValueError("Invalid range")
    left, right = match.groups()
    if not left:
        if not right or int(right) <= 0:
            raise ValueError("Invalid suffix range")
        start, end = max(0, size - int(right)), size - 1
    else:
        start, end = int(left), min(int(right), size - 1) if right else size - 1
    if start >= size or end < start:
        raise ValueError("Unsatisfiable range")
    return start, end, True


class LocalServer(ThreadingHTTPServer):
    """Carries the shared library, media jobs and folder-picker state."""

    # On Windows SO_REUSEADDR can allow two players to bind the same port.
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, address, library=None, jobs=None, review=None):
        super().__init__(address, Handler)
        self.library, self.jobs, self.review = library, jobs, review
        self.picker_lock = threading.Lock()
        self.picker_process = None

    def stop_picker(self):
        process = self.picker_process
        if process is not None and process.poll() is None:
            process.cancelled = True
            try:
                process.terminate()
            except OSError:
                pass


class Handler(BaseHTTPRequestHandler):
    server_version = "TabPlayer/0.1"

    def log_message(self, message, *args):
        if len(args) < 2 or str(args[1]) not in ("200", "206", "304"):
            super().log_message(message, *args)

    def local_request(self) -> bool:
        """Refuse other sites reaching this server through DNS rebinding."""
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def json(self, data: dict, status: int = 200):
        self.send_body(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                       "no-store", status)

    def send_body(self, body: bytes, content_type: str, cache: str, status: int = 200, head_only=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    # POST: uploads and library actions

    def do_POST(self):
        parts = urlsplit(self.path)
        if not self.local_request():
            return self.json({"error": "Use the local player window."}, 403)
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.headers.get('Host')}":
            return self.json({"error": "Open songs from the local player window."}, 403)
        in_library = parts.path.startswith("/api/library/")
        try:
            if in_library:
                return self.library_post(parts.path)
            if parts.path.startswith("/api/review/"):
                return self.review_post(parts.path)
            if parts.path != "/api/open":
                return self.json({"error": "Not found"}, 404)
            self.json(self.open_upload(parse_qs(parts.query).get("name", [""])[0]))
        except ImportFailure as error:
            self.json({"error": str(error)}, 422)
        except Exception:
            traceback.print_exc()
            self.json({"error": "The library request failed." if in_library else
                       "The review request failed." if parts.path.startswith("/api/review/") else
                       "This file could not be opened by the prototype. Try another .basstab, .song or _p.psarc file."}, 422)

    def open_upload(self, name: str) -> dict:
        """Prepare a song file sent by the browser's file picker."""
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_UPLOAD:
            raise ImportFailure("Choose a song file smaller than 1 GB.")
        suffix = Path(name).suffix.lower()
        if suffix not in charts.SONG_SUFFIXES:
            # Replying with the upload unread can reset the connection before
            # the browser sees the reason.
            while length > 0 and (chunk := self.rfile.read(min(1024 * 1024, length))):
                length -= len(chunk)
            raise ImportFailure(charts.UNSUPPORTED)
        incoming = STATE_ROOT / ".cache/incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=incoming) as folder:
            source = Path(folder) / ("selected" + suffix)
            with source.open("wb") as file:
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ImportFailure("The selected file could not be read completely.")
                    file.write(chunk)
                    remaining -= len(chunk)
            return charts.prepare(source, name)

    def library_post(self, path: str):
        length = int(self.headers.get("Content-Length", "0"))
        library, jobs = self.server.library, self.server.jobs
        if path == "/api/library/favorites/import":
            # Raw file body: a Rocksmith profile (*_PRFLDB) or a JSON song list.
            if not 0 < length <= MAX_FAVORITES_UPLOAD:
                raise ImportFailure("Choose a Rocksmith profile or song list smaller than 16 MB.")
            return self.json(library.import_favorites(self.rfile.read(length)))
        body = self.json_body(length)
        client = str(body.get("client", ""))[:64]
        if path == "/api/library/favorites":
            return self.json(library.set_favorite(str(body.get("id", "")), bool(body.get("favorite"))))
        if path == "/api/library/folders/pick/cancel":
            self.server.stop_picker()
            return self.json({"ok": True})
        if path == "/api/library/folders/pick" and os.name == "nt":
            return self.json(self.pick("pick_folder.ps1", "folder"))
        if path == "/api/library/folders/add":
            library.add_root(str(body.get("path", "")))
            return self.json(library.status())
        if path == "/api/library/folders/remove":
            library.remove_root(int(body.get("id", 0)))
            return self.json(library.status())
        if path == "/api/library/rescan":
            library.rescan()
            return self.json({"ok": True})
        if path == "/api/library/preview/cancel":
            jobs.cancel_preview(client, int(body.get("selection", 0)))
            return self.json({"ok": True})
        if path in ("/api/library/play", "/api/library/preview"):
            kind = path.rsplit("/", 1)[-1]
            return self.json(jobs.submit(kind, str(body.get("id", "")), client, int(body.get("selection", 0))))
        return self.json({"error": "Not found"}, 404)

    def review_post(self, path: str):
        """Comments, AI passes and versions of the song that is open."""
        review = self.server.review
        body = self.json_body(int(self.headers.get("Content-Length", "0")), MAX_REVIEW_BODY)
        song, version = str(body.get("song", "")), int(body.get("version", 1))
        if path == "/api/review/comment":
            return self.json(review.add_comment(song, version, float(body.get("time", 0)), str(body.get("text", ""))))
        if path == "/api/review/comment/delete":
            return self.json(review.delete_comment(song, str(body.get("id", "")), version))
        if path == "/api/review/revise":
            return self.json(review.revise(song, version))
        if path == "/api/review/cancel":
            return self.json(review.cancel(song))
        if path == "/api/review/open":
            return self.json(review.open_version(song, version))
        if path == "/api/review/original":
            return self.json(review.resolve_change(song, str(body.get("choice", ""))))
        if path == "/api/review/guidance":
            return self.json(review.set_guidance(str(body.get("text", "")), str(body.get("mode", "review"))))
        if path == "/api/review/transcribe":
            job = review.transcribe(str(body.get("path", "")), str(body.get("tuning", "")),
                                    str(body.get("style", "")), str(body.get("agent", "")),
                                    str(body.get("request", "")), str(body.get("video", "")))
            self.list_transcriptions()
            return self.json(job)
        if path == "/api/review/transcribe/cancel":
            return self.json(review.cancel_transcription(str(body.get("id", ""))))
        if path == "/api/review/transcribe/pick":
            if os.name != "nt":
                raise ImportFailure("Paste the recording's path; this system has no file picker here.")
            return self.json(self.pick("pick_recording.ps1", "file"))
        if path == "/api/review/video/pick":
            if os.name != "nt":
                raise ImportFailure("Paste the video's path; this system has no file picker here.")
            return self.json(self.pick("pick_recording.ps1", "video", "-Kind", "video"))
        if path == "/api/review/transcribe/pick/cancel":
            self.server.stop_picker()
            return self.json({"ok": True})
        request = str(body.get("request", ""))
        if path == "/api/review/overhaul/start":
            return self.json(review.overhaul(song, version, request, str(body.get("agent", "astra")),
                                             str(body.get("video", ""))))
        if path == "/api/review/overhaul/prepare":
            return self.json(review.prepare_overhaul(song, version, request, str(body.get("video", ""))))
        if path == "/api/review/overhaul/publish":
            return self.json(review.publish_overhaul(song, str(body.get("name", ""))))
        return self.json({"error": "Not found"}, 404)

    def list_transcriptions(self):
        """New songs go to the transcriber's outputs; make sure the library looks there."""
        library, folder = self.server.library, self.server.review.outputs
        if library is not None and folder is not None and not library.covers(folder):
            folder.mkdir(parents=True, exist_ok=True)
            library.add_root(str(folder))

    def json_body(self, length: int, limit: int = MAX_JSON_BODY) -> dict:
        if not 0 <= length <= limit:
            raise ImportFailure("The library request is too large.")
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            raise ImportFailure("The library request is invalid.") from None
        return body

    def pick(self, script_name: str, what: str, *arguments: str) -> dict:
        """Show a native Windows folder or file dialog. The GUI runs on an STA thread
        in a child process, so request threads never own GUI objects or block
        other requests."""
        server = self.server
        if not server.picker_lock.acquire(blocking=False):
            raise ImportFailure("A picker is already open.")
        try:
            script = RESOURCE_ROOT / "scripts" / script_name
            command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-File", str(script),
                       *arguments]
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            server.picker_process = process
            try:
                output, _ = process.communicate(timeout=PICKER_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise ImportFailure(f"The {what} picker timed out. You can paste the {what} path instead.") from None
            if getattr(process, "cancelled", False):
                return {"path": ""}  # Closing the dialog is not a failure.
            if process.returncode:
                raise ImportFailure(f"The Windows {what} picker could not open.")
            return json.loads(output.decode("utf-8-sig"))
        finally:
            server.picker_process = None
            server.picker_lock.release()

    # GET: the API, generated media and static files

    def do_HEAD(self):
        self.do_GET(head_only=True)

    def do_GET(self, head_only=False):
        if not self.local_request():
            return self.send_error(403)
        parts = urlsplit(self.path)
        path = parts.path
        if path == "/api/health":
            return self.json({"app": "tab-player", "version": VERSION})
        if path.startswith("/api/library/"):
            return self.library_get(path, parse_qs(parts.query))
        if path in REVIEW_PAGES:
            return self.review_get(path, parse_qs(parts.query))
        if path == "/api/review/export":
            return self.export(parse_qs(parts.query))
        artwork = ART_PATH.fullmatch(path)
        if artwork:
            try:
                file = self.server.library.artwork_for(artwork[1], artwork[2])
            except Exception:
                return self.send_body(ART_PLACEHOLDER, "image/svg+xml", "max-age=60", head_only=head_only)
        else:
            file = self.served_file(path)
        if file is None or not file.is_file():
            return self.send_error(404)
        self.send_file(file, immutable=path.startswith(("/songs/", "/library/")), head_only=head_only)

    def review_get(self, path: str, query: dict):
        review, song = self.server.review, query.get("song", [""])[0]
        try:
            if path.endswith("guidance"):
                return self.json(review.guidance(query.get("mode", ["review"])[0]))
            if path.endswith("jobs"):
                return self.json({"jobs": review.running()})
            if path.endswith("overhaul"):
                return self.json(review.overhaul_plan(song))
            if path.endswith("transcribe"):
                plan = review.transcription_plan()
                if plan["available"] and self.server.library is not None:
                    plan["in_library"] = self.server.library.covers(Path(plan["folder"]))
                return self.json(plan)
            if path.endswith("job"):
                return self.json(review.job(song))
            return self.json(review.status(song, int(query.get("version", ["1"])[0])))
        except (ImportFailure, ValueError) as error:
            return self.json({"error": str(error)}, 422)

    def export(self, query: dict):
        """Download one version as a .basstab of its own."""
        charts.EXPORTS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=charts.EXPORTS) as folder:
            try:
                file = self.server.review.export(query.get("song", [""])[0], int(query.get("version", ["1"])[0]), Path(folder))
            except (ImportFailure, ValueError) as error:
                return self.json({"error": str(error)}, 422)
            self.send_file(file, immutable=False, head_only=False, download=True)

    def library_get(self, path: str, query: dict):
        library = self.server.library
        value = lambda key, default="": query.get(key, [default])[0]
        try:
            if path == "/api/library/status":
                return self.json(library.status())
            if path == "/api/library/errors":
                return self.json({"items": library.errors()})
            if path == "/api/library/songs":
                return self.json(library.page(
                    query=value("q"), sort=value("sort"), descending=value("dir") == "desc", format=value("format"), favorites=value("favorites") == "1",
                    snapshot=value("snapshot"), offset=int(value("offset", "0")), anchor=value("anchor"),
                    selected=value("selected")))
            if path.startswith("/api/library/jobs/"):
                return self.json(self.server.jobs.get(path.rsplit("/", 1)[-1]))
            return self.json({"error": "Not found"}, 404)
        except (ValueError, ImportFailure) as error:
            return self.json({"error": str(error)}, 422)

    def served_file(self, path: str) -> Path | None:
        """Map a URL to a file. Only fixed names and hash-named cache entries
        are reachable; the URL never becomes part of a path otherwise."""
        if path in STATIC:
            return STATIC[path]
        media = MEDIA_PATH.fullmatch(path)
        if media:
            return self.server.library.media / media[1]
        song = SONG_PATH.fullmatch(path)
        if song:
            return charts.CACHE / song[1] / song[2]
        return None

    def send_file(self, file: Path, *, immutable: bool, head_only: bool, download=False):
        size = file.stat().st_size
        try:
            start, end, partial = byte_range(self.headers.get("Range"), size)
        except ValueError:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        content_type = CONTENT_TYPES.get(file.suffix) or mimetypes.guess_type(str(file))[0] or "application/octet-stream"
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "public, max-age=31536000, immutable" if immutable else "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        if download:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(file.name)}")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if head_only:
            return
        try:
            with file.open("rb") as source:
                source.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = source.read(min(128 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # A seek or a new song legitimately cancels an audio request.
