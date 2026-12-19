"""The bridge to the review engine, with an engine that answers from a script."""
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tabplayer import charts
from tabplayer.chart import ImportFailure
from tabplayer.projects import Projects, Source, safe_name
from tabplayer.review import Review, has_session, session_dir
from tabplayer.scanner import Scanner
from test_basstab import make_basstab

# Answers like `python -m bass_transcriber.review` and records its arguments.
FAKE_ENGINE = r'''
import json, shutil, sys, time
from pathlib import Path
args = sys.argv[1:]
here = Path(sys.argv[0])
with here.with_name("calls.jsonl").open("a") as log:
    log.write(json.dumps(args) + "\n")
def option(name):
    return args[args.index(name) + 1]
if args[0] in ("import", "migrate"):
    if here.with_name("refuse").exists():
        print(json.dumps({"ok": False, "error": "the converted version 2 differs"})); sys.exit(1)
    if args[0] == "import":
        request = json.loads(Path(args[1]).read_text(encoding="utf-8"))
        here.with_name("request.json").write_text(json.dumps(request))
        assert Path(option("--audio")).is_file()
    shutil.copyfile(here.with_name("native.basstab"), option("--output"))
    print(json.dumps({"ok": True})); sys.exit()
if args[0] == "guidance":
    store = here.with_name(f"guidance-{args[2]}.txt")
    if args[3] == "set":
        store.write_text(args[4].removeprefix("--text="))
    elif args[3] == "reset":
        store.unlink(missing_ok=True)
    text = store.read_text() if store.exists() else "default text"
    print(json.dumps({"ok": True, "guidance": text, "is_default": not store.exists(),
                      "default": "default text", "path": str(store)})); sys.exit()
if args[0] == "overhaul" and args[1] == "publish":
    print(json.dumps({"ok": True, "result": {"state": "done", "version": 4}})); sys.exit()
if args[0] == "overhaul" and args[1] == "inputs":
    agents = [{"id": "astra", "name": "GPT-6.3 Astra", "available": True, "hears": True, "usage": "ChatGPT",
               "inputs": []}, {"id": "claude", "name": "Claude", "available": True, "hears": False,
                               "usage": "Claude Code", "inputs": []}]
    print(json.dumps({"ok": True, "inputs": [{"kind": "score", "sent": True, "detail": "Notes"}],
                      "agents": agents})); sys.exit()
if args[0] == "transcribe":
    print(json.dumps({"event": "progress", "message": "Separating bass (3%)"}), flush=True)
    folder = Path(option("--output-root")) / (Path(args[1]).stem + "." + option("--tuning"))
    folder.mkdir(parents=True, exist_ok=True)
    project = folder / (Path(args[1]).stem + ".basstab")
    shutil.copyfile(here.with_name("native.basstab"), project)
    print(json.dumps({"event": "project", "path": str(project)}), flush=True)
    while here.with_name("slow").exists():
        time.sleep(.05)
    result = {"state": "done", "version": 2} if "--overhaul" in args else None
    print(json.dumps({"ok": True, "event": "done", "project": str(project), "notes": 977, "bpm": 88.4,
                      "result": result})); sys.exit()
song = Path(args[1]) if args[0] not in ("comment", "overhaul") else Path(args[2])
native = song.suffix == ".basstab"
folder = song.with_name((song.name if native else song.stem) + ".review")
second = {"number": 2, "song": str(song), "snapshot": str(folder / "v2.json")} if native else {
    "number": 2, "song": str(folder / "Song.v2.song")}
status = {"versions": [{"number": 1, "song": str(song)}, second], "comments": [], "job": None,
          "format": "basstab" if native else "tonelib"}
if args[0] == "status":
    print(json.dumps({"ok": True, "status": status}))
elif args[0] == "comment" and args[1] == "add":
    folder.mkdir(exist_ok=True); (folder / "session.json").write_text("{}")
    print(json.dumps({"ok": True, "comment": {"id": "c-1", "text": args[-1]}, "status": status}))
elif args[0] == "comment":
    print(json.dumps({"ok": False, "error": "this comment was already used for a revision"}))
elif args[0] == "export":
    shutil.copyfile(song, option("--output")); print(json.dumps({"ok": True}))
elif args[0] == "cancel":
    here.with_name("cancelled").touch(); print(json.dumps({"ok": True, "cancelled": True}))
elif args[0] == "overhaul" and args[1] == "prepare":
    trial = folder / "trials" / "overhaul-1"; trial.mkdir(parents=True); (trial / "trial.json").write_text("{}")
    print(json.dumps({"ok": True, "folder": str(trial)}))
elif args[0] in ("revise", "overhaul"):
    print(json.dumps({"event": "progress", "message": "Listening to the bass"}), flush=True)
    while here.with_name("slow").exists():
        if here.with_name("cancelled").exists():
            print(json.dumps({"ok": False, "error": "Cancelled. Nothing was changed."})); sys.exit(1)
        time.sleep(.05)
    print(json.dumps({"ok": True, "event": "done", "result": {"state": "done", "version": 3}}))
'''


class ReviewBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.engine = self.base / "engine.py"
        self.engine.write_text(FAKE_ENGINE)
        make_basstab(self.base / "native.basstab")
        patcher = patch.object(charts, "CACHE", self.base / "songs")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.prepared = []

        def prepare(path, arrangement=None):
            self.prepared.append((Path(path), arrangement))
            folder = charts.CACHE / ("b" * 64)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "audio.wav").write_bytes(b"RIFF")
            return {"id": "b" * 64, "notes": [], "title": "A/B: Song - Bass", "audio_file": "audio.wav"}

        def prepare_version(project, snapshot):
            self.prepared.append((Path(project), Path(snapshot)))
            return {"id": "c" * 64, "notes": []}

        self.projects = Projects(self.base / "projects")
        self.review = Review(prepare, [sys.executable, str(self.engine)], prepare_version=prepare_version,
                             projects=self.projects)
        self.song, self.song_id = self.add("Song.song")

    def add(self, name, selector="", **details):
        path = self.base / name
        path.parent.mkdir(exist_ok=True)
        if name.endswith(".basstab"):
            make_basstab(path)
        else:
            path.write_bytes(name.encode())
        return path, self.review.register(Source(path, selector, details))

    def start_old_review(self):
        session_dir(self.song).mkdir()
        (session_dir(self.song) / "session.json").write_text("{}")

    def calls(self):
        file = self.base / "calls.jsonl"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def finish(self, source_id):
        deadline = time.monotonic() + 30
        while self.review.job(source_id)["state"] == "running" and time.monotonic() < deadline:
            time.sleep(.05)
        return self.review.job(source_id)

    # What can be reviewed

    def test_unknown_songs_and_a_missing_engine_explain_themselves(self):
        self.assertIn("library", self.review.status("c" * 64)["reason"])
        self.assertIn("library", self.review.status("")["reason"])  # A file from the picker.
        without = Review(lambda path: None, None)
        source_id = without.register(Source(self.song))
        self.assertIn("transcriber", without.status(source_id)["reason"])
        chart = {"id": "b" * 64}
        with patch.object(without, "prepare", return_value=chart):  # Playing needs no engine.
            self.assertEqual(without.open_version(source_id, 1), {**chart, "source": source_id, "version": 1})

    def test_songs_are_found_again_after_a_restart(self):
        restarted = Review(None, self.review.engine, projects=self.projects,
                           locate={self.song_id: Source(self.song)}.get)
        self.assertTrue(restarted.status(self.song_id)["available"])

    def test_looking_at_a_song_creates_nothing_and_asks_no_engine(self):
        for name in ("Song.song", "pack_p.psarc", "Native.basstab"):
            _, source_id = self.add(name)
            before = sorted(self.base.rglob("*"))
            state = self.review.status(source_id)
            self.assertEqual((state["available"], state["current"], state["session"], state["job"]),
                             (True, 1, None, {"state": "idle"}))
            self.assertEqual(state["copies_on_edit"], name != "Native.basstab")
            self.assertEqual(sorted(self.base.rglob("*")), before)
        self.assertEqual(self.calls(), [])

    def test_two_files_with_the_same_contents_are_two_songs(self):
        _, first = self.add("one/Same.basstab")
        _, second = self.add("two/Same.basstab")
        self.assertNotEqual(first, second)
        self.review.add_comment(first, 1, 1, "only here")
        self.assertIsNotNone(self.review.status(first)["session"])
        self.assertIsNone(self.review.status(second)["session"])

    # Personal copies

    def test_the_first_comment_makes_one_personal_copy(self):
        path, source_id = self.add("pack_p.psarc", "urn:bass2", album="Record", year=1999)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        threads = [threading.Thread(target=self.review.add_comment, args=(source_id, 1, 12.3456, "-- too many"))
                   for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        imports = [call for call in self.calls() if call[0] == "import"]
        self.assertEqual(len(imports), 1)
        self.assertIn((path, "urn:bass2"), self.prepared)
        request = json.loads((self.base / "request.json").read_text())
        self.assertEqual((request["album"], request["year"]), ("Record", 1999))
        self.assertEqual({key: request["source"][key] for key in ("kind", "file", "selector", "sha256")},
                         {"kind": "rocksmith", "file": "pack_p.psarc", "selector": "urn:bass2", "sha256": digest})
        self.assertTrue(request["source"]["limits"])
        link = self.projects.find(source_id)
        self.assertEqual(link.project.name, "A_B_ Song.basstab")
        self.assertEqual(sorted(p.name for p in link.folder.iterdir()),
                         ["A_B_ Song.basstab", "A_B_ Song.basstab.review", "link.json"])
        self.assertEqual([p.name for p in self.projects.root.iterdir()], [link.folder.name])
        comment = next(call for call in self.calls() if call[0] == "comment")
        self.assertEqual(comment, ["comment", "add", str(link.project), "--version", "1", "--time", "12.346",
                                   "--text=-- too many"])
        state = self.review.status(source_id)
        self.assertTrue(state["personal"] and not state["copies_on_edit"] and not state["source_changed"])
        # The copy is found again by a new player.
        self.assertEqual(Projects(self.projects.root).find(source_id).project, link.project)

    def test_a_failed_copy_leaves_nothing_behind(self):
        _, source_id = self.add("pack_p.psarc")
        (self.base / "refuse").touch()
        with self.assertRaises(ImportFailure):
            self.review.add_comment(source_id, 1, 1, "x")
        self.assertEqual(list(self.projects.root.iterdir()), [])
        (self.base / "refuse").unlink()
        self.review.add_comment(source_id, 1, 1, "x")
        self.assertEqual(len(self.projects.links()), 1)

    def test_two_arrangements_of_one_pack_get_their_own_copies(self):
        path, first = self.add("pack_p.psarc", "bass1")
        second = self.review.register(Source(path, "bass2"))
        self.review.add_comment(first, 1, 1, "x")
        self.review.add_comment(second, 1, 1, "x")
        self.assertNotEqual(self.projects.find(first).project, self.projects.find(second).project)

    def test_a_native_project_is_edited_in_place_unless_its_folder_is_read_only(self):
        path, source_id = self.add("music/Native.basstab")
        self.review.add_comment(source_id, 1, 1, "x")
        self.assertTrue(has_session(path))
        self.assertEqual(self.projects.links(), {})
        path, source_id = self.add("cd/Native.basstab")
        with patch("tabplayer.review.can_write", return_value=False):
            self.review.add_comment(source_id, 1, 1, "x")
        self.assertFalse(has_session(path))
        self.assertEqual(self.projects.find(source_id).project.read_bytes(), path.read_bytes())

    def test_a_reviewed_tonelib_song_takes_its_history_along(self):
        self.start_old_review()
        self.assertEqual(self.review.status(self.song_id)["session"]["format"], "tonelib")
        self.assertTrue(self.review.status(self.song_id)["copies_on_edit"])
        self.review.add_comment(self.song_id, 2, 1, "more")
        self.assertEqual([call[0] for call in self.calls() if call[0] in ("migrate", "import")], ["migrate"])
        self.assertEqual(self.review.status(self.song_id)["session"]["format"], "basstab")
        self.assertTrue((session_dir(self.song) / "session.json").is_file())

    def test_an_old_review_that_cannot_be_converted_stays_in_use(self):
        self.start_old_review()
        (self.base / "refuse").touch()
        with patch("builtins.print"):
            state = self.review.add_comment(self.song_id, 1, 2, "still works")
        self.assertEqual(state["session"]["format"], "tonelib")
        self.assertEqual(self.calls()[-1][2], str(self.song))
        self.assertEqual(self.projects.links(), {})

    def test_a_changed_original_never_replaces_the_copy_by_itself(self):
        path, source_id = self.add("pack_p.psarc")
        self.review.add_comment(source_id, 1, 1, "x")
        link = self.projects.find(source_id)
        path.write_bytes(path.read_bytes())  # Rewritten with the same contents.
        self.assertFalse(self.review.status(source_id)["source_changed"])
        path.write_bytes(b"an updated pack")
        state = self.review.status(source_id)
        self.assertTrue(state["source_changed"] and state["available"])
        self.assertEqual(self.review.project_of(self.review.source(source_id)), link.project)
        self.review.resolve_change(source_id, "keep")
        self.assertFalse(self.review.status(source_id)["source_changed"])
        path.write_bytes(b"another update")
        kept = self.review.resolve_change(source_id, "replace")["kept_in"]
        self.assertTrue((Path(kept) / link.project.name).is_file())
        self.assertIsNone(self.review.status(source_id)["session"])
        self.review.add_comment(source_id, 1, 1, "new start")
        self.assertNotEqual(self.projects.find(source_id).project, link.project)
        self.assertNotEqual(Projects(self.projects.root).find(source_id).project, link.project)

    def test_a_missing_original_leaves_the_copy_reachable(self):
        path, source_id = self.add("pack_p.psarc")
        self.review.add_comment(source_id, 1, 1, "x")
        path.unlink()
        self.assertTrue(self.review.status(source_id)["available"])
        self.review.open_version(source_id, 1)
        self.assertEqual(self.prepared[-1][0], self.projects.find(source_id).project)

    def test_titles_become_safe_file_names(self):
        for title, name in (("AC/DC: Live?", "AC_DC_ Live_"), ("  ... ", "Song"), ("x" * 200, "x" * 80), ("a\nb", "a_b")):
            self.assertEqual(safe_name(title), name)

    # Versions, passes and instructions

    def test_versions_open_with_their_number_and_song(self):
        _, source_id = self.add("music/Native.basstab")
        self.review.add_comment(source_id, 1, 1, "x")
        project = self.review.project_of(self.review.source(source_id))
        chart = self.review.open_version(source_id, 2)
        self.assertEqual((chart["source"], chart["version"]), (source_id, 2))
        self.assertEqual(self.prepared[-1], (project, session_dir(project) / "v2.json"))
        self.assertEqual(self.review.open_version(source_id, 1)["version"], 1)
        with self.assertRaisesRegex(ImportFailure, "does not exist"):
            self.review.open_version(source_id, 9)
        self.start_old_review()
        self.review.open_version(self.song_id, 2)
        self.assertEqual(self.prepared[-1][0], session_dir(self.song) / "Song.v2.song")

    def test_engine_errors_come_back(self):
        _, source_id = self.add("music/Native.basstab")
        with self.assertRaisesRegex(ImportFailure, "already used"):
            self.review.delete_comment(source_id, "c-1")

    def test_an_ai_pass_runs_in_the_background_and_reports_progress(self):
        _, source_id = self.add("music/Native.basstab")
        self.review.add_comment(source_id, 1, 1, "x")
        self.assertEqual(self.review.revise(source_id, 2)["state"], "running")
        job = self.finish(source_id)
        self.assertEqual((job["state"], job["result"]["version"]), ("done", 3))
        self.assertIn("Listening to the bass", job["messages"])
        self.assertEqual(self.calls()[-1][0], "revise")

    def test_one_pass_at_a_time_and_it_can_be_cancelled(self):
        _, source_id = self.add("music/Native.basstab")
        self.review.add_comment(source_id, 1, 1, "x")
        (self.base / "slow").touch()
        self.review.revise(source_id, 1)
        with self.assertRaisesRegex(ImportFailure, "already running"):
            self.review.revise(source_id, 1)
        self.review.cancel(source_id)
        self.assertEqual(self.finish(source_id)["state"], "cancelled")

    def test_a_pass_that_outlived_the_player_is_still_shown(self):
        path, source_id = self.add("music/Native.basstab")
        self.review.add_comment(source_id, 1, 1, "x")
        record = {"id": "job-1", "state": "running", "message": "Writing", "heartbeat": time.time(), "base_version": 2}
        (session_dir(path) / "job.json").write_text(json.dumps(record))
        self.assertEqual(self.review.job(source_id)["messages"], ["Writing"])
        (session_dir(path) / "job.json").write_text(json.dumps({**record, "heartbeat": time.time() - 999}))
        self.assertEqual(self.review.job(source_id)["state"], "idle")

    def test_a_version_is_saved_as_a_file(self):
        _, source_id = self.add("music/Native.basstab")
        target = self.base / "download"
        target.mkdir()
        self.assertEqual(self.review.export(source_id, 2, target), target / "Native v2.basstab")
        self.assertTrue((target / "Native v2.basstab").is_file())

    def test_saving_a_file_never_makes_a_copy(self):
        _, source_id = self.add("pack_p.psarc")
        with self.assertRaisesRegex(ImportFailure, "Comment on this song first"):
            self.review.export(source_id, 1, self.base)
        self.assertEqual(self.projects.links(), {})

    def test_a_copy_waits_for_a_scanner_that_holds_its_files(self):
        _, source_id = self.add("pack_p.psarc")
        real, busy = os.rename, iter([True, True])

        def rename(old, new):
            if next(busy, False):
                raise PermissionError("in use")
            return real(old, new)

        with patch("tabplayer.projects.os.rename", rename):
            self.review.add_comment(source_id, 1, 1, "x")
        self.assertEqual(len(self.projects.links()), 1)

    def test_guidance_is_read_and_changed_through_the_engine(self):
        self.assertEqual(self.review.guidance(), {"guidance": "default text", "is_default": True,
                                                  "default": "default text"})
        changed = self.review.set_guidance("-- leave the slap section alone")
        self.assertEqual(changed["guidance"], "-- leave the slap section alone")
        self.assertFalse(changed["is_default"])
        self.assertEqual(self.calls()[-1], ["guidance", "--mode", "review", "set", "--text=-- leave the slap section alone"])
        self.assertTrue(self.review.guidance("overhaul")["is_default"])  # Kept apart.
        self.assertTrue(self.review.set_guidance("   ")["is_default"])
        self.assertEqual(self.calls()[-1], ["guidance", "--mode", "review", "reset"])
        with self.assertRaises(ImportFailure):
            self.review.guidance("../secrets")

    # AI Overhaul

    def test_planning_an_overhaul_creates_nothing(self):
        path, source_id = self.add("pack_p.psarc", title="Deep Groove")
        before = sorted(p for p in self.base.rglob("*") if p.name != "calls.jsonl")
        plan = self.review.overhaul_plan(source_id)
        self.assertEqual((plan["title"], plan["copies_on_edit"], plan["last_minutes"], plan["prepared"]),
                         ("Deep Groove", True, None, []))
        self.assertTrue(plan["inputs"][0]["sent"])
        self.assertEqual([agent["id"] for agent in plan["agents"]], ["astra", "claude"])
        self.assertEqual([version["number"] for version in plan["versions"]], [1])
        self.assertEqual(self.calls(), [["overhaul", "inputs", str(path)]])
        self.assertEqual(sorted(p for p in self.base.rglob("*") if p.name != "calls.jsonl"), before)
        self.assertFalse(self.review.overhaul_plan("c" * 64)["available"])

    def test_an_overhaul_copies_the_song_and_runs_beside_others(self):
        _, first = self.add("pack_p.psarc", title="One")
        _, second = self.add("music/Native.basstab", title="Two")
        (self.base / "slow").touch()
        self.review.overhaul(first, 1, "-- the solo")
        self.review.overhaul(second, 2, "")
        project = self.projects.find(first).project
        self.assertIn(["overhaul", "run", str(project), "--version", "1", "--request=-- the solo", "--agent=astra"],
                      self.calls_until(2))
        with self.assertRaisesRegex(ImportFailure, "already running"):
            self.review.overhaul(first, 1, "")
        self.assertEqual({(job["title"], job["mode"], job["state"]) for job in self.review.running()},
                         {("One", "overhaul", "running"), ("Two", "overhaul", "running")})
        self.assertEqual(self.review.overhaul_plan(first)["job"]["state"], "running")
        (self.base / "slow").unlink()
        self.assertEqual(self.finish(first)["result"]["version"], 3)
        self.assertEqual(self.finish(second)["state"], "done")

    def calls_until(self, count):
        deadline = time.monotonic() + 20
        while len(runs := [call for call in self.calls() if call[:2] == ["overhaul", "run"]]) < count \
                and time.monotonic() < deadline:
            time.sleep(.05)
        return runs

    def test_an_overhaul_names_its_agent(self):
        _, source_id = self.add("music/Native.basstab")
        self.review.overhaul(source_id, 1, "", "claude")
        self.assertEqual(self.calls_until(1)[0][-1], "--agent=claude")
        self.finish(source_id)
        with self.assertRaisesRegex(ImportFailure, "Astra or Claude"):
            self.review.overhaul(source_id, 1, "", "gemini")

    def test_only_astra_gets_a_cover_video_and_only_a_real_one(self):
        _, source_id = self.add("music/Native.basstab")
        video = self.base / "Stay cover.MP4"
        video.write_bytes(b"frames")
        self.review.overhaul(source_id, 1, "", "astra", f' "{video}" ')
        self.assertEqual(self.calls_until(1)[0][-3:], ["--agent=astra", "--video", str(video)])
        self.finish(source_id)
        link = "https://www.youtube.com/watch?v=cover123"
        self.review.overhaul(source_id, 1, "", "astra", f" {link} ")
        self.assertEqual(self.calls_until(2)[1][-2:], ["--video", link])  # The transcriber downloads it.
        self.finish(source_id)
        with self.assertRaisesRegex(ImportFailure, "Only Astra"):
            self.review.overhaul(source_id, 1, "", "claude", link)
        (self.base / "notes.txt").write_text("x")
        for agent, path, reason in (("claude", str(video), "Only Astra"),
                                    ("astra", str(self.base / "gone.mp4"), "on this computer"),
                                    ("astra", "cover.mp4", "on this computer"),
                                    ("astra", "www.youtube.com/watch?v=cover123", "paste a link"),
                                    ("astra", str(self.base / "notes.txt"), "MP4, MKV")):
            with self.assertRaisesRegex(ImportFailure, reason):
                self.review.overhaul(source_id, 1, "", agent, path)

    # New songs from recordings

    def transcriber(self):
        found = []
        review = Review(self.review.prepare, self.review.engine, projects=self.projects,
                        outputs=self.base / "outputs", on_new_song=lambda: found.append(True))
        recording = self.base / "Take.mp3"
        recording.write_bytes(b"ID3")
        return review, recording, found

    def wait(self, review, job_id):
        deadline = time.monotonic() + 30
        while (job := next(j for j in review.running() if j["id"] == job_id))["state"] == "running" \
                and time.monotonic() < deadline:
            time.sleep(.05)
        return job

    def test_a_recording_becomes_a_new_song_and_its_ai_version(self):
        review, recording, found = self.transcriber()
        self.assertEqual(review.transcription_plan()["folder"], str(self.base / "outputs"))
        job = review.transcribe(f' "{recording}" ', "EADG", "combined", "astra")
        self.assertEqual((job["mode"], job["title"], job["source"]), ("transcribe", "Take", None))
        job = self.wait(review, job["id"])
        self.assertEqual(job["state"], "done")
        self.assertEqual((job["result"]["overhaul"], job["result"]["notes"]), ({"state": "done", "version": 2}, 977))
        project = Path(job["result"]["project"])
        self.assertEqual(review.source(job["source"]).path, project)
        self.assertTrue(found)
        self.assertIn(["transcribe", str(recording), "--output-root", str(self.base / "outputs"), "--tuning", "EADG",
                       "--fingering-profile", "combined", "--overhaul", "astra"], self.calls())
        alone = self.wait(review, review.transcribe(str(recording), "BEADG", "balanced", "")["id"])
        self.assertIsNone(alone["result"]["overhaul"])
        self.assertEqual(self.calls()[-1][-4:], ["--tuning", "BEADG", "--fingering-profile", "balanced"])
        drop_d = self.wait(review, review.transcribe(str(recording), "DADG", "combined", "")["id"])
        self.assertEqual(drop_d["state"], "done")
        self.assertEqual(self.calls()[-1][-4:], ["--tuning", "DADG", "--fingering-profile", "combined"])
        steered = review.transcribe(str(recording), "EADG", "balanced", "claude", " -The intro is slapped. ")
        self.assertEqual(self.wait(review, steered["id"])["state"], "done")
        self.assertEqual(self.calls()[-1][-3:], ["--overhaul", "claude", "--request=-The intro is slapped."])
        video = self.base / "cover.mp4"
        video.write_bytes(b"frames")
        watched = review.transcribe(str(recording), "EADG", "combined", "astra", "", str(video))
        self.assertEqual(self.wait(review, watched["id"])["state"], "done")
        self.assertEqual(self.calls()[-1][-4:], ["--overhaul", "astra", "--video", str(video)])

    def test_one_transcription_at_a_time_and_it_can_be_stopped(self):
        review, recording, _ = self.transcriber()
        (self.base / "slow").touch()
        job = review.transcribe(str(recording), "EADG", "combined", "astra")
        with self.assertRaisesRegex(ImportFailure, "already being transcribed"):
            review.transcribe(str(recording), "EADG", "combined", "astra")
        self.assertEqual(review.transcription_plan()["job"]["id"], job["id"])
        deadline = time.monotonic() + 20
        while not next(j for j in review.running() if j["id"] == job["id"])["source"] and time.monotonic() < deadline:
            time.sleep(.05)
        review.cancel_transcription(job["id"])
        stopped = self.wait(review, job["id"])
        self.assertEqual(stopped["state"], "cancelled")
        self.assertTrue(stopped["source"])  # Version 1 was made before it stopped.
        with self.assertRaisesRegex(ImportFailure, "no longer running"):
            review.cancel_transcription(job["id"])

    def test_a_transcription_needs_a_real_recording_and_known_choices(self):
        review, recording, _ = self.transcriber()
        (self.base / "notes.txt").write_text("x")
        for path, tuning, style, agent, reason in (
                ("Take.mp3", "EADG", "combined", "", "on this computer"),
                (str(self.base / "gone.mp3"), "EADG", "combined", "", "on this computer"),
                (str(self.base / "notes.txt"), "EADG", "combined", "", "MP3, FLAC"),
                (str(recording), "4", "combined", "", "bass tuning"),
                (str(recording), "DGCF", "combined", "", "bass tuning"),
                (str(recording), "EADG", "fancy", "", "bass tuning"),
                (str(recording), "EADG", "combined", "gemini", "bass tuning")):
            with self.assertRaisesRegex(ImportFailure, reason):
                review.transcribe(path, tuning, style, agent)
        with self.assertRaisesRegex(ImportFailure, "for the AI pass"):
            review.transcribe(str(recording), "EADG", "combined", "", "The intro is slapped.")
        (self.base / "cover.mp4").write_bytes(b"frames")
        for agent in ("", "claude"):
            with self.assertRaisesRegex(ImportFailure, "Only Astra"):
                review.transcribe(str(recording), "EADG", "combined", agent, "", str(self.base / "cover.mp4"))
        self.assertEqual(review.running(), [])
        self.assertFalse(Review(None, None).transcription_plan()["available"])
        self.assertFalse(Review(None, self.review.engine).transcription_plan()["available"])

    def test_a_folder_for_another_agent_comes_back_by_name_only(self):
        _, source_id = self.add("music/Native.basstab")
        video = self.base / "cover.mp4"
        video.write_bytes(b"frames")
        folder = self.review.prepare_overhaul(source_id, 1, "", f' "{video}" ')
        self.assertEqual(self.calls()[-1][-2:], ["--video", str(video)])
        self.assertEqual([item["name"] for item in self.review.overhaul_plan(source_id)["prepared"]], [folder["name"]])
        self.assertEqual(self.review.publish_overhaul(source_id, folder["name"])["version"], 4)
        for name in ("..", "../../elsewhere", "", "overhaul-2"):
            with self.assertRaisesRegex(ImportFailure, "no longer exists"):
                self.review.publish_overhaul(source_id, name)

    def test_library_scans_skip_review_versions(self):
        folder = self.base / "music"
        (folder / "Song.bass.review").mkdir(parents=True)
        (folder / "Song.bass.song").write_bytes(b"x")
        (folder / "Song.bass.review" / "Song.bass.v2.song").write_bytes(b"x")
        found = list(Scanner._song_files(folder, []))
        self.assertEqual([path.name for path in found], ["Song.bass.song"])


if __name__ == "__main__":
    unittest.main()
