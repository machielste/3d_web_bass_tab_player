import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tabplayer.chart import ImportFailure
from tabplayer.review import Review, session_dir
from tabplayer.scanner import Scanner

# Answers like `python -m bass_transcriber.review` and records its arguments.
FAKE_ENGINE = r'''
import json, sys
from pathlib import Path
args = sys.argv[1:]
Path(sys.argv[0]).with_name("calls.jsonl").open("a").write(json.dumps(args) + "\n")
song = Path(args[1]) if args[0] != "comment" else Path(args[2])
folder = song.with_name(song.stem + ".review")
status = {"versions": [{"number": 1, "song": str(song)},
                       {"number": 2, "song": str(folder / "Song.v2.song")}],
          "comments": [], "job": None}
if args[0] == "status":
    print(json.dumps({"ok": True, "status": status}))
elif args[0] == "comment" and args[1] == "add":
    folder.mkdir(exist_ok=True); (folder / "session.json").write_text("{}")
    print(json.dumps({"ok": True, "comment": {"id": "c-1", "text": args[-1]}, "status": status}))
elif args[0] == "comment":
    print(json.dumps({"ok": False, "error": "this comment was already used for a revision"}))
elif args[0] == "guidance":
    store = Path(sys.argv[0]).with_name("guidance.txt")
    if args[1] == "set":
        store.write_text(args[2].removeprefix("--text="))
    elif args[1] == "reset":
        store.unlink(missing_ok=True)
    text = store.read_text() if store.exists() else "default text"
    print(json.dumps({"ok": True, "guidance": text, "is_default": not store.exists(),
                      "default": "default text", "path": str(store)}))
elif args[0] == "revise":
    print(json.dumps({"event": "progress", "message": "Listening to the bass"}), flush=True)
    print(json.dumps({"ok": True, "event": "done", "result": {"state": "done", "version": 3}}))
'''


class ReviewBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.song = self.base / "Song.song"
        self.song.write_bytes(b"song")
        self.engine = self.base / "engine.py"
        self.engine.write_text(FAKE_ENGINE)
        self.prepared = []

        def prepare(path):
            self.prepared.append(path)
            return {"id": "b" * 64, "notes": []}

        self.review = Review(prepare, [sys.executable, str(self.engine)])
        self.review.register("a" * 64, self.song)

    def tearDown(self):
        self.temp.cleanup()

    def calls(self):
        file = self.base / "calls.jsonl"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def test_unknown_songs_and_missing_engine_are_not_reviewable(self):
        self.assertFalse(self.review.status("c" * 64)["available"])
        without = Review(lambda path: None, None)
        without.register("a" * 64, self.song)
        self.assertIn("transcriber", without.status("a" * 64)["reason"])
        rocksmith = self.base / "pack_p.psarc"
        rocksmith.write_bytes(b"x")
        self.review.register("d" * 64, rocksmith)
        self.assertFalse(self.review.status("d" * 64)["available"])

    def test_a_song_without_a_session_needs_no_engine_call(self):
        state = self.review.status("a" * 64)
        self.assertEqual(state, {"available": True, "current": 1, "session": None, "job": {"state": "idle"}})
        self.assertEqual(self.calls(), [])

    def test_comments_go_to_the_engine_and_errors_come_back(self):
        state = self.review.add_comment("a" * 64, 1, 12.3456, "-- too many notes")
        self.assertEqual(state["comment"]["text"], "--text=-- too many notes")
        self.assertEqual(self.calls()[0], ["comment", "add", str(self.song.resolve()), "--version", "1",
                                           "--time", "12.346", "--text=-- too many notes"])
        self.assertEqual(self.review.status("a" * 64)["current"], 1)
        with self.assertRaisesRegex(ImportFailure, "already used"):
            self.review.delete_comment("a" * 64, "c-1")

    def test_versions_open_through_the_engine_and_become_reviewable(self):
        chart = self.review.open_version("a" * 64, 2)
        self.assertEqual(self.prepared, [session_dir(self.song) / "Song.v2.song"])
        self.assertEqual(self.review.paths[chart["id"]], (session_dir(self.song) / "Song.v2.song").resolve())
        with self.assertRaisesRegex(ImportFailure, "does not exist"):
            self.review.open_version("a" * 64, 9)

    def test_an_ai_pass_runs_in_the_background_and_reports_progress(self):
        job = self.review.revise("a" * 64, 2)
        self.assertEqual(job["state"], "running")
        deadline = time.monotonic() + 30
        while self.review.job("a" * 64)["state"] == "running" and time.monotonic() < deadline:
            time.sleep(.05)
        job = self.review.job("a" * 64)
        self.assertEqual(job["state"], "done")
        self.assertEqual(job["result"]["version"], 3)
        self.assertIn("Listening to the bass", job["messages"])
        self.assertEqual(self.calls()[-1], ["revise", str(self.song.resolve()), "--version", "2"])

    def test_guidance_is_read_and_changed_through_the_engine(self):
        self.assertEqual(self.review.guidance(), {"guidance": "default text", "is_default": True,
                                                  "default": "default text"})
        changed = self.review.set_guidance("-- leave the slap section alone")
        self.assertEqual(changed["guidance"], "-- leave the slap section alone")
        self.assertFalse(changed["is_default"])
        self.assertEqual(self.calls()[-1], ["guidance", "set", "--text=-- leave the slap section alone"])
        self.assertTrue(self.review.set_guidance("   ")["is_default"])
        self.assertEqual(self.calls()[-1], ["guidance", "reset"])

    def test_library_scans_skip_review_versions(self):
        folder = self.base / "music"
        (folder / "Song.bass.review").mkdir(parents=True)
        (folder / "Song.bass.song").write_bytes(b"x")
        (folder / "Song.bass.review" / "Song.bass.v2.song").write_bytes(b"x")
        found = list(Scanner._song_files(folder, []))
        self.assertEqual([path.name for path in found], ["Song.bass.song"])


if __name__ == "__main__":
    unittest.main()
