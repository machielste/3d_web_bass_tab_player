"""Loopback-only server. Song data leaves this computer only for an AI review pass you start."""

from __future__ import annotations

import argparse
import json
import webbrowser
from pathlib import Path
from urllib.request import urlopen

from . import charts
from .catalog import Library
from .media import MediaJobs, remove_leftovers
from .paths import DECODER, STATE_ROOT
from .projects import STAGING_PREFIX, Projects, Source
from .review import Review, find_engine, find_outputs
from .web import LocalServer


def already_running(url: str) -> bool:
    try:
        with urlopen(url + "api/health", timeout=1) as response:
            return json.load(response).get("app") == "tab-player"
    except Exception:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--file", type=Path, help="Preload a song for development or testing")
    args = parser.parse_args()
    chart = charts.prepare(args.file) if args.file else None
    source = Source(args.file.resolve()) if args.file else None
    song = f"?song={chart['id']}&source={source.id}" if chart else ""
    try:
        server = LocalServer(("127.0.0.1", args.port))
    except OSError:
        # A second double-click should return to the already running player.
        url = f"http://127.0.0.1:{args.port}/"
        if args.no_browser or not already_running(url):
            raise
        webbrowser.open(url + song)
        print(f"Tab Player is already running: {url}", flush=True)
        return
    # Only the player that owns the port tidies up after earlier runs.
    remove_leftovers(charts.CACHE, "preparing-*")
    remove_leftovers(STATE_ROOT / ".cache/incoming", "*")
    remove_leftovers(STATE_ROOT / ".cache/library", "preview-*", "*.tmp")
    remove_leftovers(charts.EXPORTS, "*")
    projects = Projects(STATE_ROOT / ".data/projects")
    remove_leftovers(projects.root, STAGING_PREFIX + "*")
    server.library = Library(STATE_ROOT / ".data/library.sqlite3", STATE_ROOT / ".cache/library", projects)
    server.review = Review(charts.prepare, find_engine(), prepare_version=charts.prepare_version,
                           projects=projects, locate=server.library.locate, outputs=find_outputs(),
                           on_new_song=server.library.rescan)
    if source:
        server.review.register(source)
    server.jobs = MediaJobs(server.library, charts.prepare, charts.CACHE, DECODER, on_play=server.review.opened)
    server.library.start()
    url = f"http://127.0.0.1:{server.server_port}/{song}"
    print(f"Tab Player: {url}", flush=True)
    print("Keep this window open while playing. Press Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.library.close()
        server.stop_picker()
        server.server_close()
